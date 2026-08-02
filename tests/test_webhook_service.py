"""NEW integration tests for the ported WebhookService.process().

These drive the orchestrator end-to-end with fakes for every injected port, but
the REAL LeadQualificationFSM, prompt-builder, and gemini-tools — so the FSM
gating, tool loop, post-loop fallbacks, handoff/persist, and idempotency
behaviors are exercised for real. The AI is faked (no network): a queue of
AIResponse objects drives the tool loop.
"""

from __future__ import annotations

import base64
from types import SimpleNamespace
from typing import Any

import pytest

from app.domain.entities import (
    AIResponse,
    ChannelType,
    Client,
    ClientFeatures,
    ClientLeadField,
    ClientStatus,
    Conversation,
    ConversationState,
    IncomingComment,
    IncomingMessage,
    Message,
    MessageDirection,
    Product,
    ResolvedChannel,
    StoryReply,
)
from app.services.lead_qualification_fsm import LeadQualificationFSM
from app.services.webhook_service import PendingTurn, WebhookDependencies, WebhookService


# --- builders --------------------------------------------------------------


def features(**over):
    base = dict(
        bot_enabled=True, voice_enabled=True, comment_replies_enabled=True,
        story_reply_enabled=False, monthly_message_limit=None,
    )
    base.update(over)
    return ClientFeatures(**base)


def make_client(**over):
    base = dict(
        id="client-1", business_name="Acme", business_type=ChannelType.INSTAGRAM,
        features=features(), status=ClientStatus.ENABLED, human_handoff_method="email",
        owner_id="o", owner_email="o@x.com", owner_phone="0600",
    )
    from app.domain.entities import BusinessType
    base["business_type"] = BusinessType.CLOTHING
    base.update(over)
    return Client(**base)


def make_field(key, label, *, required=True, ftype="text"):
    return ClientLeadField(
        id=f"i-{key}", client_id="client-1", field_key=key, label=label,
        field_type=ftype, is_required=required, sort_order=0, created_at="t",
    )


def make_msg(text="hello", *, mid="mid-1", audio=None, image=None, story=None):
    return IncomingMessage(
        channel=ChannelType.INSTAGRAM, external_user_id="CUST", external_message_id=mid,
        channel_identifier="PAGE_1", text=text, timestamp="2026-07-21T00:00:00.000Z",
        raw_payload={"k": "v"}, page_id="PAGE_1", audio_url=audio, image_url=image, story_reply=story,
    )


def make_conversation(*, state=ConversationState.NEW, metadata=None):
    return Conversation(
        id="conv-1", client_id="client-1", client_channel_id="chan-1",
        channel=ChannelType.INSTAGRAM, external_user_id="CUST", state=state,
        metadata=metadata if metadata is not None else {}, created_at="t", updated_at="t",
    )


def make_product(pid="p1", name="Blue Shoe", images=None, category="Footwear"):
    from app.domain.entities import BusinessType
    return Product(
        id=pid, name=name, product_type=BusinessType.CLOTHING, client_id="client-1",
        category=category, price=20.0, status="AVAILABLE",
        image_urls=images if images is not None else [],
    )


# A UUID that satisfies UUID_REGEX (3rd group [1-5]…, 4th group [89ab]…).
VALID_UUID = "11111111-1111-4111-8111-111111111111"


def ai_text(text):
    return AIResponse(text=text, function_calls=[], content={"role": "model", "parts": [{"text": text}]})


def ai_call(name, args, text="", call_id=None):
    parts: list[Any] = []
    if text:
        parts.append({"text": text})
    parts.append({"functionCall": {"name": name, "args": args}})
    return AIResponse(
        text=text, function_calls=[{"name": name, "args": args, "id": call_id}],
        content={"role": "model", "parts": parts},
    )


# --- fakes -----------------------------------------------------------------


class FakeIdempotency:
    def __init__(self, claim=True):
        self._claim = claim
        self.released = []
        self.claimed = []

    def claim_message_id(self, *, message_id, channel_type, channel_identifier):
        self.claimed.append(message_id)
        return self._claim

    def release_message_id(self, *, message_id, channel_type, channel_identifier):
        self.released.append(message_id)


class FakeResolution:
    def __init__(self, resolved=None):
        self._resolved = resolved or ResolvedChannel(
            client_id="client-1", channel_id="chan-1", channel_type=ChannelType.INSTAGRAM,
            access_token="tok", external_id="PAGE_1", page_id="PAGE_1",
        )

    def resolve_incoming_channel(self, event):
        return self._resolved


class FakeClientRepo:
    def __init__(self, client):
        self._client = client

    def find_by_id(self, client_id):
        return self._client


class FakeAgentRepo:
    def __init__(self):
        self.calls = 0

    def find_active_by_client_id(self, client_id):
        self.calls += 1
        return None


class FakeLeadFieldRepo:
    def __init__(self, fields):
        self._fields = fields

    def list_by_client_id(self, client_id):
        return self._fields


class FakeConversationRepo:
    def __init__(self, conversation):
        self._conv = conversation
        self.state_updates = []
        self.metadata_updates = []
        self.resets = []

    def find_or_create_by_external_user(self, **_):
        return self._conv

    def update_state(self, conversation_id, state):
        self.state_updates.append((conversation_id, state))

    def update_metadata(self, conversation_id, metadata):
        self.metadata_updates.append((conversation_id, metadata))

    def reset_conversation(self, conversation_id):
        self.resets.append(conversation_id)


class FakeMessageRepo:
    def __init__(self, inbound_count=0):
        self.appended = []
        self._count = inbound_count

    def append(self, **kwargs):
        self.appended.append(kwargs)
        return SimpleNamespace(id=f"m{len(self.appended)}")

    def count_inbound_since(self, client_id, since_iso):
        return self._count


class FakeLeadRepo:
    def __init__(self):
        self.created = []

    def create_lead(self, *, client_id, conversation_id, data):
        self.created.append({"client_id": client_id, "conversation_id": conversation_id, "data": data})
        return SimpleNamespace(id="lead-1")


class FakeProductRepo:
    def __init__(self, names=None, by_ids=None):
        self._names = names or []
        self._by_ids = by_ids or {}

    def list_available_names(self, client_id):
        return self._names

    def list_available_by_ids(self, client_id, ids):
        return [self._by_ids[i] for i in ids if i in self._by_ids]


class FakeProductProvider:
    def __init__(self, products=None, raises=None, image_products=None, image_raises=None):
        self._products = products or []
        self._raises = raises
        self._image_products = self._products if image_products is None else image_products
        self._image_raises = image_raises
        self.calls = []
        self.image_calls = []

    def search_products(self, **kwargs):
        self.calls.append(kwargs)
        if self._raises:
            raise self._raises
        return self._products

    def search_products_by_image(self, **kwargs):
        self.image_calls.append(kwargs)
        if self._image_raises:
            raise self._image_raises
        return self._image_products


class FakeNotification:
    def __init__(self):
        self.notifications = []

    def notify_owner(self, **kwargs):
        self.notifications.append(kwargs)


class FakeMemory:
    def __init__(self, history=None):
        self._history = history or []

    def get_recent(self, conversation_id, limit=15, since=None):
        return self._history


class FakeAIResponseService:
    def __init__(self, responses=None, *, text="", raises=None, image_reply="Found it.", image_raises=None):
        self._responses = list(responses or [])
        self._text = text
        self._raises = raises
        self._image_reply = image_reply
        self._image_raises = image_raises
        self.tool_calls = 0
        self.text_prompts = []
        self.image_calls = []
        self.tool_call_kwargs = []

    def generate_with_tools(self, **kwargs):
        self.tool_calls += 1
        self.tool_call_kwargs.append(kwargs)
        if self._raises:
            raise self._raises
        return self._responses.pop(0)

    def generate_text(self, *, prompt, max_output_tokens=None, client_id=None):
        self.text_prompts.append(prompt)
        return self._text

    def describe_image(self, **_):
        return "blue jacket"

    def transcribe_audio(self, **_):
        return "transcribed text"

    def generate_image_product_reply(self, **kwargs):
        self.image_calls.append(kwargs)
        if self._image_raises:
            raise self._image_raises
        return self._image_reply


class FakeChannelProvider:
    channel = ChannelType.INSTAGRAM

    def __init__(self, messages=None, comments=None, *, supports_comments=True, supports_private=True):
        self._messages = messages or []
        self._comments = comments or []
        self.sent = []
        self.comment_replies = []
        self.private_replies = []
        if not supports_comments:
            del self.parse_comment_webhook
            del self.reply_to_comment
        if not supports_private:
            del self.send_private_reply_to_comment

    def parse_webhook(self, payload):
        return self._messages

    def parse_comment_webhook(self, payload):
        return self._comments

    def send_message(self, **kwargs):
        self.sent.append(kwargs)

    def reply_to_comment(self, **kwargs):
        self.comment_replies.append(kwargs)

    def send_private_reply_to_comment(self, **kwargs):
        self.private_replies.append(kwargs)


def build_service(*, provider, ai, client=None, fields=None, conversation=None,
                  idempotency=None, product_provider=None, product_repo=None,
                  message_repo=None, lead_repo=None, notification=None, resolution=None,
                  conv_repo=None, memory=None):
    client = client or make_client()
    fields = fields if fields is not None else [make_field("phone", "Phone")]
    conversation = conversation or make_conversation()
    deps = WebhookDependencies(
        client_repository=FakeClientRepo(client),
        agent_repository=FakeAgentRepo(),
        client_lead_field_repository=FakeLeadFieldRepo(fields),
        conversation_repository=conv_repo or FakeConversationRepo(conversation),
        message_repository=message_repo or FakeMessageRepo(),
        lead_repository=lead_repo or FakeLeadRepo(),
        product_repository=product_repo or FakeProductRepo(),
        product_provider=product_provider or FakeProductProvider(),
        webhook_idempotency_repository=idempotency or FakeIdempotency(),
        notification_provider=notification or FakeNotification(),
        channel_providers=[provider],
        memory_service=memory or FakeMemory(),
        ai_response_service=ai,
        lead_fsm=LeadQualificationFSM(),
        channel_resolution_service=resolution or FakeResolution(),
    )
    return WebhookService(deps), deps


# --- tests -----------------------------------------------------------------


def run_process(service, provider):
    """Test helper standing in for the old single-shot `process()`: runs each
    comment/message the provider yields through the new ingest/flush split
    synchronously and immediately — one message, one flush, no cross-message
    merging. The async WebhookMessageBuffer (production) is what actually
    merges rapid-fire messages into one turn; that's covered separately in
    test_webhook_buffer.py. Mirrors what the buffer does per message: ingest,
    eagerly run the image search inline if there's a photo, then flush."""
    parse_comments = getattr(provider, "parse_comment_webhook", None)
    for comment in (parse_comments({}) if parse_comments else []):
        service.process_incoming_comment(provider, comment)

    for incoming in provider.parse_webhook({}):
        result = service.ingest_message(provider, incoming)
        if result is None:
            continue

        image_results = []
        image_error = None
        if incoming.image_url:
            try:
                image_results.append(service.search_products_for_image(result.client, incoming))
            except Exception as error:  # noqa: BLE001
                image_error = error

        pending = PendingTurn(
            resolved_channel=result.resolved_channel,
            client=result.client,
            conversation_id=result.conversation_id,
            provider=provider,
            external_user_id=result.incoming.external_user_id,
            page_id=result.incoming.page_id,
            texts=[result.text_contribution] if result.text_contribution else [],
            has_story_reply=result.has_story_reply,
            has_image=incoming.image_url is not None,
            claimed_message_ids=[incoming.external_message_id] if incoming.external_message_id else [],
        )
        service.generate_and_send_reply(pending, image_results, image_error)


def test_happy_path_text_reply():
    provider = FakeChannelProvider(messages=[make_msg("hi there")])
    ai = FakeAIResponseService(responses=[ai_text("Salam, kifach n3awnek?")])
    service, deps = build_service(provider=provider, ai=ai)

    run_process(service, provider)

    assert len(provider.sent) == 1
    assert provider.sent[0]["message"] == "Salam, kifach n3awnek?"
    assert provider.sent[0]["image_urls"] is None
    # inbound + outbound appended
    directions = [m["direction"] for m in deps.message_repository.appended]
    assert directions == [MessageDirection.INBOUND, MessageDirection.OUTBOUND]
    # no handoff -> update_state called, no lead created
    assert len(deps.conversation_repository.state_updates) == 1
    assert deps.lead_repository.created == []


def test_duplicate_message_skipped():
    provider = FakeChannelProvider(messages=[make_msg(mid="dup")])
    ai = FakeAIResponseService(responses=[ai_text("x")])
    service, deps = build_service(provider=provider, ai=ai, idempotency=FakeIdempotency(claim=False))

    run_process(service, provider)

    assert provider.sent == []
    assert ai.tool_calls == 0


def test_bot_disabled_skips():
    provider = FakeChannelProvider(messages=[make_msg()])
    ai = FakeAIResponseService(responses=[ai_text("x")])
    service, _ = build_service(provider=provider, ai=ai, client=make_client(features=features(bot_enabled=False)))

    run_process(service, provider)
    assert provider.sent == []


def test_disabled_client_status_skips():
    provider = FakeChannelProvider(messages=[make_msg()])
    ai = FakeAIResponseService(responses=[ai_text("x")])
    service, _ = build_service(provider=provider, ai=ai, client=make_client(status=ClientStatus.DISABLED))

    run_process(service, provider)
    assert provider.sent == []


def test_story_reply_without_flag_skips():
    provider = FakeChannelProvider(messages=[make_msg(story=StoryReply(story_id="s1", story_url="u"))])
    ai = FakeAIResponseService(responses=[ai_text("x")])
    service, _ = build_service(provider=provider, ai=ai)  # story_reply_enabled defaults False

    run_process(service, provider)
    assert provider.sent == []


def test_voice_disabled_static_reply():
    provider = FakeChannelProvider(messages=[make_msg(audio="http://a/v.ogg")])
    ai = FakeAIResponseService(responses=[])
    service, deps = build_service(
        provider=provider, ai=ai, client=make_client(features=features(voice_enabled=False))
    )

    run_process(service, provider)
    assert "voice messages" in provider.sent[0]["message"]
    # no AI tool call spent
    assert ai.tool_calls == 0
    # inbound [voice message] + outbound static, then updated_at bump
    assert deps.message_repository.appended[0]["text"] == "[voice message]"
    assert len(deps.conversation_repository.state_updates) == 1


def test_search_products_tool_loop_sets_active_products():
    provider = FakeChannelProvider(messages=[make_msg("do you have jackets")])
    ai = FakeAIResponseService(responses=[
        ai_call("search_products", {"query": "jackets"}),
        ai_text("Here are some jackets."),
    ])
    pp = FakeProductProvider(products=[make_product("p1", "Denim Jacket", images=["http://img/1.jpg"])])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    run_process(service, provider)

    assert pp.calls[0]["query"] == "jackets"
    assert provider.sent[0]["message"] == "Here are some jackets."
    # activeProducts persisted in metadata patch
    patch = deps.conversation_repository.metadata_updates[-1][1]
    assert patch["activeProducts"]["productIds"] == ["p1"]


def test_function_call_id_is_threaded_into_the_matching_function_response():
    provider = FakeChannelProvider(messages=[make_msg("do you have jackets")])
    ai = FakeAIResponseService(responses=[
        ai_call("search_products", {"query": "jackets"}, call_id="fc-123"),
        ai_text("Here are some jackets."),
    ])
    pp = FakeProductProvider(products=[make_product("p1", "Denim Jacket", images=["http://img/1.jpg"])])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    run_process(service, provider)

    # conversation_contents is mutated in place across the loop, so inspect
    # the final captured state: [..., functionCall(model), functionResponse
    # (user), finalReply(model)]. The functionResponse's id must match the
    # functionCall's id (gemini-3.5-flash-lite's recommended pairing).
    contents = ai.tool_call_kwargs[-1]["conversation_contents"]
    function_call_turn = next(
        c for c in contents if c["role"] == "model" and "functionCall" in c["parts"][0]
    )
    function_response_turn = next(
        c for c in contents if c["role"] == "user" and "functionResponse" in c["parts"][0]
    )
    assert function_call_turn["parts"][0]["functionCall"]["name"] == "search_products"
    assert function_response_turn["parts"][0]["functionResponse"]["id"] == "fc-123"


def test_handoff_creates_lead_resets_and_notifies():
    provider = FakeChannelProvider(messages=[make_msg("I want to buy this")])
    ai = FakeAIResponseService(responses=[
        ai_call("save_lead_info", {"phone": "0600"}),
        ai_text("Thanks, noted."),
    ])
    service, deps = build_service(provider=provider, ai=ai, fields=[make_field("phone", "Phone")])

    run_process(service, provider)

    # FSM: intent + phone present -> handoff
    assert len(deps.lead_repository.created) == 1
    assert deps.lead_repository.created[0]["data"] == {"phone": "0600"}
    assert deps.conversation_repository.resets == ["conv-1"]
    assert len(deps.notification_provider.notifications) == 1
    notification = deps.notification_provider.notifications[0]
    assert notification["subject"] == "New lead: Acme"
    # Body is labelled lines built from the client's own lead fields, NOT the
    # raw JSON dump the TS source sent.
    assert notification["body"] == "Phone: 0600"
    assert "{" not in notification["body"]
    # handoff path does NOT call update_state
    assert deps.conversation_repository.state_updates == []


def test_escalate_to_human_handoff():
    provider = FakeChannelProvider(messages=[make_msg("I need a human")])
    ai = FakeAIResponseService(responses=[
        ai_call("update_conversation_action", {"action": "ESCALATE_TO_HUMAN", "product_ids": []}),
        ai_text("A team member will follow up."),
    ])
    service, deps = build_service(provider=provider, ai=ai)

    run_process(service, provider)

    assert len(deps.lead_repository.created) == 1
    assert "Human handoff requested" in deps.notification_provider.notifications[0]["subject"]


def test_confirm_order_missing_fields_not_confirmed():
    provider = FakeChannelProvider(messages=[make_msg("confirm my order")])
    ai = FakeAIResponseService(responses=[
        ai_call("update_conversation_action", {"action": "CONFIRM_ORDER", "product_ids": []}),
        ai_text("Checking..."),
    ])
    service, deps = build_service(provider=provider, ai=ai, fields=[make_field("phone", "Phone")])

    run_process(service, provider)

    # phone missing -> not confirmed -> no lead created via orderConfirmed
    assert deps.lead_repository.created == []


def test_send_images_collects_and_sends_photos():
    product = make_product(VALID_UUID, "Denim Jacket", images=["http://img/1.jpg", "http://img/2.jpg"])
    provider = FakeChannelProvider(messages=[make_msg("send me photos of the jacket")])
    ai = FakeAIResponseService(responses=[
        ai_call("search_products", {"query": "jacket"}),
        ai_call("update_conversation_action", {"action": "SEND_IMAGES", "product_ids": [product.id]}, text="Here you go."),
    ])
    pp = FakeProductProvider(products=[product])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    run_process(service, provider)

    assert provider.sent[0]["image_urls"] == ["http://img/1.jpg", "http://img/2.jpg"]
    patch = deps.conversation_repository.metadata_updates[-1][1]
    assert product.id in patch["offeredImageProductIds"]


def test_send_images_zero_resolved_apology():
    provider = FakeChannelProvider(messages=[make_msg("send photos")])
    # SEND_IMAGES with a valid-UUID id that resolves to no product/images.
    ai = FakeAIResponseService(responses=[
        ai_call("update_conversation_action",
                {"action": "SEND_IMAGES", "product_ids": [VALID_UUID]},
                text="Sure!"),
    ])
    service, deps = build_service(provider=provider, ai=ai)

    run_process(service, provider)

    assert provider.sent[0]["message"] == "Let me double check on those photos for you and follow up shortly."
    assert provider.sent[0]["image_urls"] is None


def test_ai_failure_uses_fallback_message():
    provider = FakeChannelProvider(messages=[make_msg()])
    ai = FakeAIResponseService(raises=RuntimeError("gemini boom"))
    service, _ = build_service(provider=provider, ai=ai)

    run_process(service, provider)

    assert "having trouble responding" in provider.sent[0]["message"]


def test_empty_reply_fallback():
    provider = FakeChannelProvider(messages=[make_msg()])
    ai = FakeAIResponseService(responses=[ai_text("")])  # no text, no calls
    service, _ = build_service(provider=provider, ai=ai)

    run_process(service, provider)

    assert "tell me a bit more" in provider.sent[0]["message"]


def test_order_confirmation_without_gate_is_rewritten():
    provider = FakeChannelProvider(messages=[make_msg("ok")])
    # model claims confirmation in text but never called CONFIRM_ORDER; phone missing.
    ai = FakeAIResponseService(responses=[ai_text("Your order is confirmed!")])
    service, _ = build_service(provider=provider, ai=ai, fields=[make_field("phone", "Phone")])

    run_process(service, provider)

    assert provider.sent[0]["message"] == "Before I can confirm that, I still need: Phone."


def test_release_claim_on_failure_before_send():
    provider = FakeChannelProvider(messages=[make_msg(mid="mid-x")])
    ai = FakeAIResponseService(responses=[ai_text("hi")])
    # message repo raises on the FIRST (inbound) append -> failure before send.
    class BoomRepo(FakeMessageRepo):
        def append(self, **kwargs):
            raise RuntimeError("db down")
    idem = FakeIdempotency()
    service, deps = build_service(provider=provider, ai=ai, idempotency=idem, message_repo=BoomRepo())

    run_process(service, provider)

    assert provider.sent == []
    assert idem.released == ["mid-x"]  # released so redelivery retries


def test_no_release_when_no_external_message_id():
    provider = FakeChannelProvider(messages=[make_msg(mid=None)])
    ai = FakeAIResponseService(responses=[ai_text("hi")])
    class BoomRepo(FakeMessageRepo):
        def append(self, **kwargs):
            raise RuntimeError("db down")
    idem = FakeIdempotency()
    service, _ = build_service(provider=provider, ai=ai, idempotency=idem, message_repo=BoomRepo())

    run_process(service, provider)
    assert idem.released == []


def test_browse_catalog_sets_browsing_state():
    provider = FakeChannelProvider(messages=[make_msg("what do you sell")])
    ai = FakeAIResponseService(responses=[
        ai_call("list_available_products", {}),
        ai_text("We have shoes and jackets."),
    ])
    repo = FakeProductRepo(names=[{"id": "p1", "name": "Shoe"}, {"id": "p2", "name": "Jacket"}])
    service, deps = build_service(provider=provider, ai=ai, product_repo=repo)

    run_process(service, provider)

    # action BROWSE_CATALOG -> next state BROWSING
    assert deps.conversation_repository.state_updates[-1][1] == ConversationState.BROWSING


def test_search_products_failure_returns_error_to_model_not_empty():
    provider = FakeChannelProvider(messages=[make_msg("jackets")])
    from app.errors import AppError
    ai = FakeAIResponseService(responses=[
        ai_call("search_products", {"query": "jackets"}),
        ai_text("Sorry, please try again."),
    ])
    pp = FakeProductProvider(raises=AppError("boom", 502, "PRODUCT_SEARCH_FAILED"))
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    run_process(service, provider)

    # error is swallowed into a tool result; the turn still completes
    assert len(provider.sent) == 1
    # activeProducts untouched (no metadata activeProducts patch)
    patches = deps.conversation_repository.metadata_updates
    assert all("activeProducts" not in p for _, p in patches)


def test_image_message_uses_vector_search_and_dedicated_model(monkeypatch):
    import app.services.webhook_service as ws
    monkeypatch.setattr(
        ws.httpx, "get",
        lambda url, **k: SimpleNamespace(is_success=True, status_code=200,
                                          headers={"content-type": "image/jpeg"}, content=b"\xff\xd8"),
    )
    provider = FakeChannelProvider(messages=[make_msg(text="", image="http://img/photo.jpg")])
    ai = FakeAIResponseService(responses=[], image_reply="This looks like our Denim Jacket, $20.")
    pp = FakeProductProvider(products=[make_product("p1", "Denim Jacket", images=["http://img/1.jpg"])])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    run_process(service, provider)

    # No caption -> the raw placeholder is what's persisted/used for FSM, NOT a
    # synthesized keyword description (that whole step is gone).
    inbound = deps.message_repository.appended[0]
    assert inbound["text"] == "[The customer sent a photo]"
    assert inbound["metadata"]["isImageMessage"] is True

    # The photo went straight to image-vector search, not the text tool loop.
    assert ai.tool_calls == 0
    assert len(pp.image_calls) == 1
    assert pp.image_calls[0]["client_id"] == "client-1"
    assert pp.image_calls[0]["mime_type"] == "image/jpeg"

    # The dedicated model's reply is sent as-is.
    assert len(ai.image_calls) == 1
    assert ai.image_calls[0]["candidates"][0]["id"] == "p1"
    assert provider.sent[0]["message"] == "This looks like our Denim Jacket, $20."

    # Candidates become the turn's active products, same as a real search_products
    # tool call would, so downstream continuity (SEND_IMAGES, etc.) keeps working.
    patch = deps.conversation_repository.metadata_updates[-1][1]
    assert patch["activeProducts"]["productIds"] == ["p1"]


def test_image_message_no_candidates_apology_skips_model_call(monkeypatch):
    import app.services.webhook_service as ws
    monkeypatch.setattr(
        ws.httpx, "get",
        lambda url, **k: SimpleNamespace(is_success=True, status_code=200,
                                          headers={"content-type": "image/jpeg"}, content=b"\xff\xd8"),
    )
    provider = FakeChannelProvider(messages=[make_msg(text="", image="http://img/photo.jpg")])
    ai = FakeAIResponseService(responses=[])
    pp = FakeProductProvider(products=[])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    run_process(service, provider)

    assert len(pp.image_calls) == 1
    assert ai.image_calls == []
    assert "couldn't quite match" in provider.sent[0]["message"]


def test_image_plus_text_merged_turn_uses_tool_loop_with_search_products_dropped(monkeypatch):
    # NEW: a merged turn (text + image in the same debounce batch) still goes
    # through the normal tool loop, but with the already-fetched candidates
    # injected as context and search_products removed from the tool list.
    import app.services.webhook_service as ws
    monkeypatch.setattr(
        ws.httpx, "get",
        lambda url, **k: SimpleNamespace(is_success=True, status_code=200,
                                          headers={"content-type": "image/jpeg"}, content=b"\xff\xd8"),
    )
    text_msg = make_msg("do you have this in blue?", mid="m1")
    image_msg = make_msg("", mid="m2", image="http://img/photo.jpg")
    provider = FakeChannelProvider(messages=[text_msg, image_msg])
    ai = FakeAIResponseService(responses=[ai_text("Yes, we have it in blue!")])
    pp = FakeProductProvider(products=[make_product("p1", "Denim Jacket", images=["http://img/1.jpg"])])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    # Merge the two messages into ONE pending turn manually (mirrors what the
    # async WebhookMessageBuffer does across a real debounce window).
    r1 = service.ingest_message(provider, text_msg)
    r2 = service.ingest_message(provider, image_msg)
    image_results = [service.search_products_for_image(r2.client, image_msg)]
    pending = PendingTurn(
        resolved_channel=r1.resolved_channel, client=r1.client, conversation_id=r1.conversation_id,
        provider=provider, external_user_id=r1.incoming.external_user_id, page_id=r1.incoming.page_id,
        texts=[r1.text_contribution, *([r2.text_contribution] if r2.text_contribution else [])],
        has_story_reply=False, has_image=True, claimed_message_ids=["m1", "m2"],
    )

    service.generate_and_send_reply(pending, image_results, None)

    assert ai.tool_calls == 1
    tools_used = ai.tool_call_kwargs[0]["tools"]
    tool_names = {fd["name"] for fd in tools_used[0]["function_declarations"]}
    assert "search_products" not in tool_names
    assert {"save_lead_info", "update_conversation_action", "list_available_products"} <= tool_names

    # The candidates note (not a search_products call) carried the pre-fetched
    # product into the conversation.
    contents = ai.tool_call_kwargs[0]["conversation_contents"]
    assert any("vector search against it already found" in p["parts"][0]["text"] for p in contents)

    assert provider.sent[0]["message"] == "Yes, we have it in blue!"
    patch = deps.conversation_repository.metadata_updates[-1][1]
    assert patch["activeProducts"]["productIds"] == ["p1"]


def test_image_plus_text_no_candidates_note_says_no_match_and_still_runs_loop(monkeypatch):
    import app.services.webhook_service as ws
    monkeypatch.setattr(
        ws.httpx, "get",
        lambda url, **k: SimpleNamespace(is_success=True, status_code=200,
                                          headers={"content-type": "image/jpeg"}, content=b"\xff\xd8"),
    )
    text_msg = make_msg("do you have this?", mid="m1")
    image_msg = make_msg("", mid="m2", image="http://img/photo.jpg")
    provider = FakeChannelProvider(messages=[])
    ai = FakeAIResponseService(responses=[ai_text("Let me help you find something similar.")])
    pp = FakeProductProvider(products=[])
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    r1 = service.ingest_message(provider, text_msg)
    r2 = service.ingest_message(provider, image_msg)
    image_results = [service.search_products_for_image(r2.client, image_msg)]
    pending = PendingTurn(
        resolved_channel=r1.resolved_channel, client=r1.client, conversation_id=r1.conversation_id,
        provider=provider, external_user_id=r1.incoming.external_user_id, page_id=r1.incoming.page_id,
        texts=[r1.text_contribution], has_story_reply=False, has_image=True,
        claimed_message_ids=["m1", "m2"],
    )

    service.generate_and_send_reply(pending, image_results, None)

    assert ai.tool_calls == 1
    contents = ai.tool_call_kwargs[0]["conversation_contents"]
    assert any("no close catalog match was found" in p["parts"][0]["text"] for p in contents)
    assert provider.sent[0]["message"] == "Let me help you find something similar."


def test_comment_public_and_private_reply():
    comment = IncomingComment(
        channel=ChannelType.INSTAGRAM, comment_id="c1", channel_identifier="PAGE_1",
        media_id="m1", parent_comment_id=None, from_user_id="CUST", from_username="sam",
        text="bghit nchri", timestamp="t", raw_payload={},
    )
    provider = FakeChannelProvider(messages=[], comments=[comment])
    ai = FakeAIResponseService(text="Salam! sifetna lik f DM 📩")
    service, deps = build_service(provider=provider, ai=ai)

    run_process(service, provider)

    assert provider.comment_replies[0]["comment_id"] == "c1"
    # "bghit nchri" is purchase intent -> private DM sent
    assert len(provider.private_replies) == 1


def test_comment_no_private_reply_without_intent():
    comment = IncomingComment(
        channel=ChannelType.INSTAGRAM, comment_id="c2", channel_identifier="PAGE_1",
        media_id="m1", parent_comment_id=None, from_user_id="CUST", from_username="sam",
        text="nice post", timestamp="t", raw_payload={},
    )
    provider = FakeChannelProvider(messages=[], comments=[comment])
    ai = FakeAIResponseService(text="Thanks! 🙏")
    service, provider_deps = build_service(provider=provider, ai=ai)

    run_process(service, provider)
    assert provider.comment_replies[0]["comment_id"] == "c2"
    assert provider.private_replies == []


def test_comment_from_business_itself_skipped():
    # from_user_id equals the resolved external_id -> loop prevention.
    comment = IncomingComment(
        channel=ChannelType.INSTAGRAM, comment_id="c3", channel_identifier="PAGE_1",
        media_id=None, parent_comment_id=None, from_user_id="PAGE_1", from_username="biz",
        text="bghit nchri", timestamp="t", raw_payload={},
    )
    provider = FakeChannelProvider(messages=[], comments=[comment])
    ai = FakeAIResponseService(text="reply")
    service, _ = build_service(provider=provider, ai=ai)

    run_process(service, provider)
    assert provider.comment_replies == []


def test_history_becomes_conversation_contents():
    history = [
        Message(id="1", conversation_id="conv-1", client_id="client-1", channel=ChannelType.INSTAGRAM,
                direction=MessageDirection.INBOUND, text="salam", created_at="t"),
        Message(id="2", conversation_id="conv-1", client_id="client-1", channel=ChannelType.INSTAGRAM,
                direction=MessageDirection.OUTBOUND, text="salam khouya", created_at="t"),
    ]
    provider = FakeChannelProvider(messages=[make_msg("hi")])
    captured = {}
    class CapturingAI(FakeAIResponseService):
        def generate_with_tools(self, **kwargs):
            # snapshot at call time (the service mutates the list afterwards)
            if "contents" not in captured:
                captured["contents"] = list(kwargs["conversation_contents"])
            return super().generate_with_tools(**kwargs)
    ai = CapturingAI(responses=[ai_text("ok")])
    service, _ = build_service(provider=provider, ai=ai, memory=FakeMemory(history))

    run_process(service, provider)

    contents = captured["contents"]
    assert contents[0] == {"role": "user", "parts": [{"text": "salam"}]}
    assert contents[1] == {"role": "model", "parts": [{"text": "salam khouya"}]}
    # then the runtime-context user turn
    assert "Conversation state:" in contents[2]["parts"][0]["text"]


def test_merge_image_candidates_dedupes_by_id_preserving_first_seen_order():
    from app.services.webhook_service import ImageSearchResult, _merge_image_candidates

    p1 = make_product("p1", "Denim Jacket")
    p1_dup = make_product("p1", "Denim Jacket (re-ranked)")  # same id, later search
    p2 = make_product("p2", "Leather Bag")
    results = [
        ImageSearchResult(image_base64="a", mime_type="image/jpeg", candidates=[p1]),
        ImageSearchResult(image_base64="b", mime_type="image/jpeg", candidates=[p1_dup, p2]),
    ]

    merged = _merge_image_candidates(results)

    assert [p.id for p in merged] == ["p1", "p2"]
    assert merged[0] is p1  # first-seen instance wins, not the later duplicate


def test_multi_image_burst_merges_candidates_and_sends_all_photos_to_model(monkeypatch):
    # A burst of two DIFFERENT product photos, no caption on either -> image-only
    # branch, but candidates from BOTH images should be unioned and BOTH photos
    # handed to the disambiguation model.
    import app.services.webhook_service as ws

    def fake_get(url, **_k):
        content = b"\xff\xd8" if "1.jpg" in url else b"\x89PNG"
        return SimpleNamespace(is_success=True, status_code=200,
                                headers={"content-type": "image/jpeg"}, content=content)

    monkeypatch.setattr(ws.httpx, "get", fake_get)
    photo_1 = make_msg("", mid="m1", image="http://img/1.jpg")
    photo_2 = make_msg("", mid="m2", image="http://img/2.jpg")
    provider = FakeChannelProvider(messages=[])
    ai = FakeAIResponseService(responses=[], image_reply="You sent a jacket and a bag!")
    pp = FakeProductProvider()  # unused directly; we call search_products_for_image per photo below

    first_photo_base64 = base64.b64encode(b"\xff\xd8").decode("ascii")

    def image_products(client_id, image_base64, mime_type, caption, limit):
        if image_base64 == first_photo_base64:
            return [make_product("p1", "Denim Jacket")]
        return [make_product("p2", "Leather Bag")]

    pp.search_products_by_image = image_products
    service, deps = build_service(provider=provider, ai=ai, product_provider=pp)

    r1 = service.ingest_message(provider, photo_1)
    r2 = service.ingest_message(provider, photo_2)
    image_results = [
        service.search_products_for_image(r1.client, photo_1),
        service.search_products_for_image(r2.client, photo_2),
    ]
    pending = PendingTurn(
        resolved_channel=r1.resolved_channel, client=r1.client, conversation_id=r1.conversation_id,
        provider=provider, external_user_id=r1.incoming.external_user_id, page_id=r1.incoming.page_id,
        texts=[], has_story_reply=False, has_image=True, claimed_message_ids=["m1", "m2"],
    )

    service.generate_and_send_reply(pending, image_results, None)

    call_kwargs = ai.image_calls[0]
    assert {c["id"] for c in call_kwargs["candidates"]} == {"p1", "p2"}
    assert len(call_kwargs["images"]) == 2
    assert provider.sent[0]["message"] == "You sent a jacket and a bag!"
