"""Port of services/webhook-service.ts — the inbound orchestrator.

Faithful 1:1 port of the control flow, rewritten synchronously (like the rest of
the provider/repo layer; the FastAPI route offloads work to a threadpool).
Every branch, precedence, fallback string, and idempotency rule is preserved.

Deliberate, flagged adaptations (search "FLAG"):
  * SYNC: no `await`; dependencies are the injected sync ports.
  * The 25s AbortController AI timeout is NOT hard-enforced here — the wrapper is
    a passthrough. A provider error/timeout still routes to the AI-failure
    fallback, so the OBSERVABLE outcome on timeout (the bilingual fallback reply)
    is unchanged; wiring the hard deadline to the provider's HTTP timeout is
    deferred (same AbortSignal deferral flagged in the Gemini provider).
  * image/audio downloads use httpx (sync) instead of `fetch`.
  * Sentry captures -> log_error (the established infra->log convention).
  * JS `Set` (insertion-ordered) -> dedup-preserving lists (`_add_unique`).
  * JS number/string coercion is reproduced (`_js_number`/`_js_string`) so
    serialized lead data matches `JSON.stringify`/`String(...)` output.

NEW capability, not in the ported TS source (added per updated product
direction): incoming customer photos no longer go through a caption-then-
text-search interceptor, and the whole `process()` loop body has been split in
two so a per-customer debounce buffer (`app/services/webhook_buffer.py`,
async, NOT in the TS source either) can merge rapid-fire messages into one
turn before generating a reply:

  * `ingest_message` — the immediate, synchronous half: idempotency, channel/
    client/feature gates, conversation lookup, and inbound message persistence.
    Runs once per incoming message, as soon as it arrives.
  * `search_products_for_image` — started the INSTANT a photo message is
    ingested (by the buffer, as a background task), not after the debounce
    window closes. Downloads the photo once, embeds it, and vector-searches
    the catalog directly — replacing the old describe-image-as-keywords-then-
    text-search interceptor.
  * `generate_and_send_reply` — the deferred half, run once per flushed
    debounce batch: merges the batch's text, branches on image-only /
    image+text / text-only (see the method docstring), generates the reply,
    sends it, and persists the resulting state.

This module itself stays fully synchronous, per the existing architecture rule
(sync repos/providers; async only at the edge) — `webhook_buffer.py` is the
one place that owns the timers/background tasks and always calls into this
module via a thread offload, matching the existing route-level convention.
"""

from __future__ import annotations

import base64
import json
import math
import re
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Any

import httpx

from app.domain.entities import (
    ActiveConversationProduct,
    ChannelType,
    Client,
    ClientStatus,
    ConversationState,
    IncomingComment,
    IncomingMessage,
    MessageDirection,
    NormalizedIncomingMessage,
    Product,
    ResolvedChannel,
    StoryReply,
)
from app.errors import AppError
from app.lib.lead_field_utils import (
    PURCHASE_INTENT_REGEX,
    find_likely_product_lead_field,
    has_lead_value,
    normalize_field_key,
    read_lead_value,
)
from app.lib.lead_notification_format import format_lead_notification
from app.lib.product_metadata_fields import coerce_attribute_filter_values
from app.lib.prompt_builder import (
    build_comment_private_reply_prompt,
    build_comment_reply_prompt,
    build_runtime_context,
    build_system_prompt,
    to_model_product,
)
from app.logging_config import log_error, logger
from app.providers.ai.gemini_tools import build_tools_for_client

_UUID_REGEX = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[1-5][0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$",
    re.IGNORECASE,
)

# Completed-tense order/booking confirmation in the reply text. No \b/\w, so
# plain IGNORECASE (unicode accent folding, matching JS `i`).
_ORDER_CONFIRMATION_PATTERN = re.compile(
    r"(confirmed|confirm[ée]e?|order (?:is |has been )?(?:placed|confirmed)|"
    r"booking (?:is |has been )?confirmed|r[ée]servation confirm[ée]e|"
    r"commande confirm[ée]e|تم التأكيد|تأكدات|تقيدات)",
    re.IGNORECASE,
)

# The model claiming it's sending a photo. Latin-only tokens with \b -> ASCII
# (matches JS's ASCII \b).
_IMAGE_PROMISE_PATTERN = re.compile(
    r"\b(photo|photos|picture|pictures|image|images|tswira|tsawer|sawer|tssawer)\b",
    re.IGNORECASE | re.ASCII,
)

_QUESTION_PATTERN = re.compile("[?؟]")

# A tool call that returned undefined-for-skip (coerce_lead_field_value).
_UNSET = object()

_AI_TIMEOUT_MS = 25000
_MAX_IMAGES_PER_PRODUCT = 3
_MAX_IMAGES_TOTAL = 15

_AI_FALLBACK_MESSAGE = (
    "Sorry, I'm having trouble responding right now — please try again in a moment."
    "\n\nعذراً، أواجه مشكلة تقنية حالياً، حاول مرة أخرى بعد قليل."
)
_EMPTY_REPLY_FALLBACK_MESSAGE = (
    "Sorry, could you tell me a bit more about what you're looking for?"
    "\n\nعذراً، هل يمكنك توضيح أكثر ما الذي تبحث عنه؟"
)
_ORDER_CONFIRMED_FALLBACK_MESSAGE = (
    "Your order is confirmed — we'll reach out shortly to finalize the details. Thank you!"
    "\n\nتم تأكيد طلبك، غادي نتواصلو معاك قريب باش نكملو التفاصيل. شكراً!"
)
_ESCALATION_FALLBACK_MESSAGE = (
    "Thanks — I've passed this to a member of our team who will follow up with you shortly."
    "\n\nشكراً، وصّلت الموضوع لواحد من الفريق ديالنا وغادي يتواصل معاك قريب."
)
_VOICE_DISABLED_MESSAGE = (
    "Sorry, I can't listen to voice messages — could you type your message instead?"
    "\n\nعذراً، لا يمكنني الاستماع للرسائل الصوتية — من فضلك اكتب رسالتك."
)
# NEW (not in the ported TS source): image-only turn, vector search found nothing.
_IMAGE_NO_MATCH_MESSAGE = (
    "I couldn't quite match that to something in our catalog — could you tell me "
    "a bit more about what you're looking for?"
    "\n\nما قدرتش نلقى شي حاجة شبيهة ف الكتالوغ — قوليا شوية على أكثر شنو كتقلب عليه؟"
)


@dataclass
class ToolState:
    lead_data: dict[str, Any]
    active_products: list[ActiveConversationProduct]
    # JS Sets (insertion-ordered, deduped) -> lists via _add_unique.
    ask_image_product_ids: list[str]
    send_image_product_ids: list[str]
    send_images_requested: bool
    action: str | None
    escalate_to_human: bool
    product_field_key: str | None
    order_confirmed: bool


@dataclass
class WebhookDependencies:
    """Mirror of the TS `dependencies` object (all injected ports)."""

    client_repository: Any
    agent_repository: Any
    client_lead_field_repository: Any
    conversation_repository: Any
    message_repository: Any
    lead_repository: Any
    product_repository: Any
    product_provider: Any
    webhook_idempotency_repository: Any
    notification_provider: Any
    channel_providers: list[Any]
    memory_service: Any
    ai_response_service: Any
    lead_fsm: Any
    channel_resolution_service: Any


@dataclass
class IngestResult:
    """Return shape of `ingest_message` — NEW (not in the ported TS source):
    what the debounce buffer needs to fold this message into a pending batch."""

    incoming: IncomingMessage
    resolved_channel: ResolvedChannel
    client: Client
    conversation_id: str
    # None for a bare image with no caption — it's persisted (see
    # ingest_message) but contributes no text to the merged reply-generation
    # input. Always set for text/audio (even the "could not be transcribed"
    # placeholder counts as real text, matching prior behavior).
    text_contribution: str | None
    has_story_reply: bool


@dataclass
class ImageSearchResult:
    """Return shape of `search_products_for_image` — NEW (not in the ported TS
    source). The downloaded bytes are kept so the flush-time model call (image-
    only or image+text branch) doesn't have to download the photo again."""

    image_base64: str
    mime_type: str
    candidates: list[Product]


@dataclass
class PendingTurn:
    """Accumulated state for one debounced batch of messages from the same
    customer — NEW (not in the ported TS source). Built and owned by the async
    buffer coordinator (`webhook_buffer.py`) across possibly-multiple
    `ingest_message` calls, then handed to `generate_and_send_reply` once the
    rolling window closes."""

    resolved_channel: ResolvedChannel
    client: Client
    conversation_id: str
    provider: Any
    external_user_id: str
    page_id: str | None = None
    texts: list[str] = field(default_factory=list)
    has_story_reply: bool = False
    has_image: bool = False
    claimed_message_ids: list[str] = field(default_factory=list)


def _add_unique(target: list[str], value: str) -> None:
    if value not in target:
        target.append(value)


def _js_number(value: Any) -> Any:
    """JS has one number type; an integer-valued float serializes without `.0`."""
    if isinstance(value, bool):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def _js_string(value: Any) -> str:
    """`String(value)` for JS number/boolean."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else repr(value)
    return str(value)


def _tools_without_search_products(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """NEW (not in the ported TS source): for an image+text merged turn, the
    image side already ran its own vector search (`search_products_for_image`)
    — dropping the text-search tool for that one call keeps the model from
    redundantly re-searching by keyword for the same photo. Every other tool
    (save_lead_info, update_conversation_action, list_available_products) is
    kept."""
    return [
        {
            **tool,
            "function_declarations": [
                fd
                for fd in tool.get("function_declarations", [])
                if fd.get("name") != "search_products"
            ],
        }
        for tool in tools
    ]


def _build_image_candidates_note(candidates: list[dict[str, Any]]) -> str:
    if not candidates:
        return "The customer also sent a photo, but no close catalog match was found for it."
    return (
        "The customer also sent a photo. A vector search against it already found these "
        "catalog matches (most similar first) — they're already reflected in the active "
        "products above; do not call search_products again for this photo:\n"
        + json.dumps(candidates, separators=(",", ":"), ensure_ascii=False)
    )


def _merge_image_candidates(results: list[ImageSearchResult]) -> list[Product]:
    """NEW (not in the ported TS source): dedupe/union candidates across every
    image in a debounced batch, by product id, first-appearance order. A
    customer sending 2-3 angles of one item, or two different products in one
    burst, should surface every match found — not just whatever the first
    photo's search turned up."""
    seen: dict[str, Product] = {}
    for result in results:
        for product in result.candidates:
            seen.setdefault(product.id, product)
    return list(seen.values())


class WebhookService:
    def __init__(self, dependencies: WebhookDependencies) -> None:
        self.dependencies = dependencies

    # ------------------------------------------------------------------ ingest
    def ingest_message(self, provider: Any, incoming: IncomingMessage) -> IngestResult | None:
        """Synchronous per-message intake — the immediate half of what used to
        be the single `process()` loop body. Claims idempotency, resolves the
        channel/client and applies feature gates, transcribes audio inline,
        persists the conversation lookup + inbound message row, and checks the
        monthly limit. Reply generation is NOT done here — it's deferred to
        the debounce buffer's flush (`generate_and_send_reply`), which may
        merge this message with others from the same customer arriving within
        the rolling window. Returns None when nothing further is needed:
        a duplicate delivery, a disabled tenant/feature, or a message already
        fully handled inline (the voice-disabled reply)."""
        try:
            if incoming.external_message_id:
                claimed = self.dependencies.webhook_idempotency_repository.claim_message_id(
                    message_id=incoming.external_message_id,
                    channel_type=incoming.channel,
                    channel_identifier=incoming.channel_identifier,
                )
                if not claimed:
                    logger.info(
                        "Skipping duplicate webhook message",
                        {
                            "channelType": incoming.channel,
                            "externalUserId": incoming.external_user_id,
                            "messageId": incoming.external_message_id,
                        },
                    )
                    return None

            resolved_channel = self.dependencies.channel_resolution_service.resolve_incoming_channel(
                incoming
            )

            client = self.dependencies.client_repository.find_by_id(resolved_channel.client_id)
            if client is None or client.status != ClientStatus.ENABLED:
                logger.warning(
                    "Tenant not found or disabled",
                    {"channel": incoming.channel, "channelIdentifier": incoming.channel_identifier},
                )
                self._release_claim(incoming)
                return None
            if not client.features.bot_enabled:
                logger.info(
                    "Skipping message: bot_enabled is off",
                    {"clientId": client.id, "channel": incoming.channel},
                )
                self._release_claim(incoming)
                return None
            if incoming.story_reply and not client.features.story_reply_enabled:
                logger.info(
                    "Skipping story reply: story_reply_enabled is off",
                    {"clientId": client.id, "channel": incoming.channel},
                )
                self._release_claim(incoming)
                return None

            self.dependencies.agent_repository.find_active_by_client_id(client.id)

            if incoming.audio_url and not client.features.voice_enabled:
                self._reply_voice_disabled(
                    provider=provider, resolved_channel=resolved_channel, incoming=incoming
                )
                return None  # fully handled inline (a reply WAS sent) — claim kept

            # Interceptor step: audio -> transcript (still runs inline; only
            # image matching was moved out of this synchronous path — see
            # search_products_for_image, started eagerly by the buffer). A
            # bare image with no caption is persisted but contributes no text
            # of its own to the merged reply-generation input.
            if incoming.audio_url:
                message_text = self._transcribe_incoming_audio(
                    incoming.audio_url, resolved_channel.client_id
                )
                text_contribution: str | None = message_text
            elif incoming.image_url:
                caption = (incoming.text or "").strip()
                message_text = caption or "[The customer sent a photo]"
                text_contribution = caption or None
            else:
                message_text = incoming.text
                text_contribution = incoming.text

            normalized = self._normalize_incoming(replace(incoming, text=message_text), resolved_channel)

            conversation = self.dependencies.conversation_repository.find_or_create_by_external_user(
                client_id=normalized.client_id,
                client_channel_id=normalized.channel_id,
                channel=normalized.channel_type,
                external_user_id=normalized.external_user_id,
            )

            inbound_metadata: dict[str, Any] = {"raw": normalized.raw_payload}
            if incoming.audio_url:
                inbound_metadata["isVoiceMessage"] = True
                inbound_metadata["audioUrl"] = incoming.audio_url
            if incoming.image_url:
                inbound_metadata["isImageMessage"] = True
                inbound_metadata["imageUrl"] = incoming.image_url
            if normalized.story_reply:
                inbound_metadata["storyReplyId"] = normalized.story_reply.story_id
                inbound_metadata["storyUrl"] = normalized.story_reply.story_url
            self.dependencies.message_repository.append(
                conversation_id=conversation.id,
                client_id=normalized.client_id,
                channel=normalized.channel_type,
                direction=MessageDirection.INBOUND,
                external_message_id=normalized.external_message_id,
                text=normalized.text,
                metadata=inbound_metadata,
            )

            self._check_monthly_message_limit(client)

            return IngestResult(
                incoming=incoming,
                resolved_channel=resolved_channel,
                client=client,
                conversation_id=conversation.id,
                text_contribution=text_contribution,
                has_story_reply=normalized.story_reply is not None,
            )
        except Exception as error:  # noqa: BLE001
            self._release_claim(incoming)
            log_error(
                "webhook_processing_failed",
                {
                    "channel_type": incoming.channel,
                    "external_user_id": incoming.external_user_id,
                    "message_id": incoming.external_message_id,
                    "outbound_sent": False,
                },
                error,
            )
            return None

    def _release_claim(self, incoming: IncomingMessage) -> None:
        if incoming.external_message_id:
            self.dependencies.webhook_idempotency_repository.release_message_id(
                message_id=incoming.external_message_id,
                channel_type=incoming.channel,
                channel_identifier=incoming.channel_identifier,
            )

    # ------------------------------------------------------- eager image step
    def search_products_for_image(self, client: Client, incoming: IncomingMessage) -> ImageSearchResult:
        """NEW (not in the ported TS source): started the INSTANT a photo
        message is ingested (by the buffer, as a background task) — running in
        parallel with the rest of the debounce window, not after it. Downloads
        the photo once, embeds it (+ caption, if any) as a RETRIEVAL_QUERY
        vector, and vector-searches the catalog directly. Both the downloaded
        bytes and the candidates are reused at flush time by whichever branch
        the merged turn ends up in, so the photo is never downloaded twice."""
        response = httpx.get(incoming.image_url)
        if not response.is_success:
            raise AppError(
                f"Failed to download image: {response.status_code}", 502, "IMAGE_DOWNLOAD_FAILED"
            )
        mime_type = _resolve_image_mime_type(response.headers.get("content-type"), incoming.image_url)
        image_base64 = base64.b64encode(response.content).decode("ascii")

        candidates = self.dependencies.product_provider.search_products_by_image(
            client_id=client.id,
            image_base64=image_base64,
            mime_type=mime_type,
            caption=incoming.text,
            limit=5,
        )
        return ImageSearchResult(image_base64=image_base64, mime_type=mime_type, candidates=candidates)

    # -------------------------------------------------------------- generate
    def generate_and_send_reply(
        self,
        pending: PendingTurn,
        image_search_results: list[ImageSearchResult] | None = None,
        image_search_error: Exception | None = None,
    ) -> None:
        """Runs once per flushed debounce batch — the deferred second half of
        what `ingest_message` doesn't do inline. Merges the batch's text
        contributions and branches:

          * image-only (an image, no text anywhere in the batch): the
            candidates a vector search already found for EVERY image in the
            batch (merged/deduped — see `_merge_image_candidates`) go straight
            to the dedicated image-reply model along with all the photos — no
            tool loop.
          * image + text: the normal tool loop runs, but the already-fetched,
            merged candidates are injected as a pre-fetched context note and
            `search_products` is dropped from the tool list for this call only.
          * text-only: the normal tool loop, unchanged.

        Then runs the same post-processing as before (self-heal fallbacks,
        order-confirmation guard, empty-reply fallback, send, persist,
        handoff/lead-create/reset or state update)."""
        client = pending.client
        resolved_channel = pending.resolved_channel
        merged_text = "\n".join(t for t in pending.texts if t)
        outbound_sent = False

        try:
            client_lead_fields = self.dependencies.client_lead_field_repository.list_by_client_id(
                client.id
            )
            conversation = self.dependencies.conversation_repository.find_or_create_by_external_user(
                client_id=client.id,
                client_channel_id=resolved_channel.channel_id,
                channel=resolved_channel.channel_type,
                external_user_id=pending.external_user_id,
            )

            metadata = conversation.metadata or {}
            history = self.dependencies.memory_service.get_recent(
                conversation.id, 15, metadata.get("resetAt")
            )
            existing_lead_data = metadata.get("leadData")
            if existing_lead_data is None:
                existing_lead_data = {}

            initial_fsm_outcome = self.dependencies.lead_fsm.evaluate(
                current_state=conversation.state,
                customer_message=merged_text,
                existing_data=existing_lead_data,
                required_lead_fields=client_lead_fields,
            )

            active_products_meta = metadata.get("activeProducts")
            initial_active = (
                active_products_meta.get("products")
                if isinstance(active_products_meta, dict)
                else None
            ) or []
            tool_state = self._create_initial_tool_state(
                initial_fsm_outcome.lead_data, client_lead_fields, initial_active
            )
            runtime_context = build_runtime_context(
                state=initial_fsm_outcome.next_state,
                lead_data=tool_state.lead_data,
                client_lead_fields=client_lead_fields,
                active_products=tool_state.active_products,
            ) + (
                "\n\nNote: the customer's latest message is a reply to one of the business's Instagram stories — acknowledge that context naturally."
                if pending.has_story_reply
                else ""
            )
            conversation_contents: list[dict[str, Any]] = [
                *self._build_conversation_contents(history),
                {"role": "user", "parts": [{"text": runtime_context}]},
            ]
            tools = build_tools_for_client(client_lead_fields)
            system_prompt = build_system_prompt(
                business_name=client.business_name, business_type=client.business_type
            )

            ai_generated_text = ""
            ai_generation_failed = False
            offered_image_product_ids = metadata.get("offeredImageProductIds") or []

            try:
                if image_search_error is not None:
                    raise image_search_error

                results = image_search_results or []
                candidates = _merge_image_candidates(results)

                if pending.has_image and not merged_text:
                    # Image-only: no tool loop for this turn.
                    tool_state.active_products = [
                        self._to_active_conversation_product(p) for p in candidates
                    ]
                    if not candidates:
                        ai_generated_text = _IMAGE_NO_MATCH_MESSAGE
                    else:
                        ai_generated_text = self.dependencies.ai_response_service.generate_image_product_reply(
                            system_prompt=system_prompt,
                            conversation_contents=conversation_contents,
                            images=[
                                {"image_base64": r.image_base64, "mime_type": r.mime_type}
                                for r in results
                            ],
                            candidates=[to_model_product(p) for p in tool_state.active_products],
                            client_id=client.id,
                        ).strip()
                elif pending.has_image and merged_text:
                    # Image + text: normal tool loop, candidates pre-fetched.
                    tool_state.active_products = [
                        self._to_active_conversation_product(p) for p in candidates
                    ]
                    candidates_note = _build_image_candidates_note(
                        [to_model_product(p) for p in tool_state.active_products]
                    )
                    conversation_contents.append({"role": "user", "parts": [{"text": candidates_note}]})
                    ai_generated_text = self._run_tool_loop(
                        system_prompt=system_prompt,
                        client=client,
                        conversation_contents=conversation_contents,
                        tools=_tools_without_search_products(tools),
                        client_lead_fields=client_lead_fields,
                        tool_state=tool_state,
                        offered_image_product_ids=offered_image_product_ids,
                    )
                else:
                    ai_generated_text = self._run_tool_loop(
                        system_prompt=system_prompt,
                        client=client,
                        conversation_contents=conversation_contents,
                        tools=tools,
                        client_lead_fields=client_lead_fields,
                        tool_state=tool_state,
                        offered_image_product_ids=offered_image_product_ids,
                    )
            except Exception as error:  # noqa: BLE001
                ai_generation_failed = True
                log_error(
                    "webhook_ai_generation_failed",
                    {
                        "client_id": client.id,
                        "channel_type": resolved_channel.channel_type,
                        "external_user_id": pending.external_user_id,
                        "conversation_id": conversation.id,
                    },
                    error,
                )

            if ai_generation_failed:
                ai_generated_text = _AI_FALLBACK_MESSAGE

            fsm_outcome = self.dependencies.lead_fsm.evaluate(
                current_state=conversation.state,
                customer_message=merged_text,
                existing_data=tool_state.lead_data,
                required_lead_fields=client_lead_fields,
            )

            will_handoff = (
                tool_state.escalate_to_human or fsm_outcome.handoff_ready or tool_state.order_confirmed
            )

            send_image_products = self._resolve_products_for_image_action(
                client.id, tool_state.active_products, list(tool_state.send_image_product_ids)
            )
            image_urls = self._collect_product_images(send_image_products)

            if tool_state.send_images_requested and len(image_urls) == 0:
                logger.warning(
                    "SEND_IMAGES resolved to zero images",
                    {
                        "conversationId": conversation.id,
                        "clientId": client.id,
                        "requestedProductIds": list(tool_state.send_image_product_ids),
                    },
                )
                ai_generated_text = "Let me double check on those photos for you and follow up shortly."

            ai_replied_with_a_question = bool(_QUESTION_PATTERN.search(ai_generated_text))
            if (
                not tool_state.send_images_requested
                and len(tool_state.ask_image_product_ids) == 0
                and not ai_replied_with_a_question
                and len(image_urls) == 0
                and ai_generated_text.strip()
                and _IMAGE_PROMISE_PATTERN.search(ai_generated_text)
            ):
                # Only self-heal for a product the reply ACTUALLY NAMES.
                fallback_products = [
                    product
                    for product in tool_state.active_products
                    if (len(product.image_urls or []) > 0)
                    and product.name.lower() in ai_generated_text.lower()
                ]
                fallback_image_urls = self._collect_product_images(fallback_products)

                if len(fallback_image_urls) > 0:
                    image_urls = fallback_image_urls
                    logger.warning(
                        "model_promised_images_without_send_images_call",
                        {
                            "conversationId": conversation.id,
                            "clientId": client.id,
                            "resolvedProductIds": [p.id for p in fallback_products],
                        },
                    )
                else:
                    logger.warning(
                        "model_promised_images_without_send_images_call_no_fallback",
                        {"conversationId": conversation.id, "clientId": client.id},
                    )

            if (
                ai_generated_text.strip()
                and not tool_state.order_confirmed
                and _ORDER_CONFIRMATION_PATTERN.search(ai_generated_text)
            ):
                missing_fields = [
                    f
                    for f in client_lead_fields
                    if f.is_required and not has_lead_value(tool_state.lead_data, f.field_key)
                ]
                logger.warning(
                    "model_confirmed_order_without_gate",
                    {
                        "conversationId": conversation.id,
                        "clientId": client.id,
                        "missingFieldKeys": [f.field_key for f in missing_fields],
                    },
                )
                ai_generated_text = (
                    f"Before I can confirm that, I still need: "
                    f"{', '.join(f.label for f in missing_fields)}."
                    if len(missing_fields) > 0
                    else "Let me just double check that for you before confirming — one moment."
                )

            if not ai_generated_text.strip():
                ai_generated_text = (
                    _ORDER_CONFIRMED_FALLBACK_MESSAGE
                    if tool_state.order_confirmed
                    else _ESCALATION_FALLBACK_MESSAGE
                    if tool_state.escalate_to_human
                    else _EMPTY_REPLY_FALLBACK_MESSAGE
                )

            pending.provider.send_message(
                access_token=resolved_channel.access_token,
                channel_identifier=resolved_channel.external_id,
                to=pending.external_user_id,
                page_id=resolved_channel.page_id if resolved_channel.page_id is not None else pending.page_id,
                message=ai_generated_text or ".",
                image_urls=image_urls if len(image_urls) > 0 else None,
            )
            outbound_sent = True

            outbound_metadata: dict[str, Any] = {"leadData": fsm_outcome.lead_data}
            if len(image_urls) > 0:
                outbound_metadata["imageUrls"] = image_urls
            self.dependencies.message_repository.append(
                conversation_id=conversation.id,
                client_id=client.id,
                channel=resolved_channel.channel_type,
                direction=MessageDirection.OUTBOUND,
                external_message_id=None,
                text=ai_generated_text,
                metadata=outbound_metadata,
            )

            metadata_patch: dict[str, Any] = {"leadData": fsm_outcome.lead_data}
            actually_sent_product_ids = (
                [p.id for p in send_image_products] if len(image_urls) > 0 else []
            )
            if len(tool_state.ask_image_product_ids) > 0 or len(actually_sent_product_ids) > 0:
                metadata_patch["offeredImageProductIds"] = list(
                    dict.fromkeys(
                        [
                            *offered_image_product_ids,
                            *tool_state.ask_image_product_ids,
                            *actually_sent_product_ids,
                        ]
                    )
                )

            if len(tool_state.active_products) > 0:
                metadata_patch["activeProducts"] = {
                    "productIds": [p.id for p in tool_state.active_products],
                    "products": tool_state.active_products,
                }

            if len(metadata_patch) > 0:
                self.dependencies.conversation_repository.update_metadata(conversation.id, metadata_patch)

            if will_handoff:
                persisted_lead_data = self._build_persisted_lead_data(
                    fsm_outcome.lead_data, client_lead_fields
                )
                lead = self.dependencies.lead_repository.create_lead(
                    client_id=client.id, conversation_id=conversation.id, data=persisted_lead_data
                )
                # Reset BEFORE notifying — the reset is what prevents a re-fire
                # on the next message; a notification failure must not skip it.
                self.dependencies.conversation_repository.reset_conversation(conversation.id)
                # DIVERGENCE from the TS source (deliberate): the source pasted
                # `JSON.stringify(data, null, 2)` into the owner's alert, so the
                # message arrived as braces, quotes and camelCase keys. This
                # renders the same data as labelled lines, using THIS client's
                # configured lead fields for the labels/order and its business
                # type for the headline noun — so a restaurant reads "New
                # reservation request" and a clinic "New appointment request".
                subject, body = format_lead_notification(
                    business_name=client.business_name,
                    business_type=client.business_type,
                    lead_data=persisted_lead_data,
                    client_lead_fields=client_lead_fields,
                    escalated=tool_state.escalate_to_human,
                )
                self.dependencies.notification_provider.notify_owner(
                    client=client,
                    subject=subject,
                    body=body,
                    lead_id=lead.id,
                )
            else:
                next_state = (
                    ConversationState.BROWSING
                    if tool_state.action == "BROWSE_CATALOG"
                    else fsm_outcome.next_state
                )
                self.dependencies.conversation_repository.update_state(conversation.id, next_state)
        except Exception as error:  # noqa: BLE001
            # Failed before any reply went out: release every claim in this
            # batch so redelivery reprocesses. If a reply was already sent,
            # keep the claims (redelivery would double-message).
            if not outbound_sent:
                for message_id in pending.claimed_message_ids:
                    self.dependencies.webhook_idempotency_repository.release_message_id(
                        message_id=message_id,
                        channel_type=resolved_channel.channel_type,
                        channel_identifier=resolved_channel.external_id,
                    )
            log_error(
                "webhook_processing_failed",
                {
                    "channel_type": resolved_channel.channel_type,
                    "external_user_id": pending.external_user_id,
                    "message_ids": pending.claimed_message_ids,
                    "outbound_sent": outbound_sent,
                },
                error,
            )

    def _run_tool_loop(
        self,
        *,
        system_prompt: str,
        client: Client,
        conversation_contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        client_lead_fields: list[Any],
        tool_state: ToolState,
        offered_image_product_ids: list[str],
    ) -> str:
        """The tool-calling loop (up to 2 attempts + a text-only synthesis pass
        if it ends on an unanswered tool call) — extracted out of
        `generate_and_send_reply` so the image+text branch can reuse it with a
        filtered `tools` list. May raise; the caller applies the AI-failure
        fallback."""
        ai_generated_text = ""
        last_attempt_had_tool_calls_no_text = False

        for attempt in range(2):
            ai_response = self._generate_ai_response_with_timeout(
                system_prompt=system_prompt,
                client_id=client.id,
                conversation_contents=conversation_contents,
                tools=tools,
            )
            has_text = len(ai_response.text.strip()) > 0
            will_continue = len(ai_response.function_calls) > 0 and attempt < 1

            conversation_contents.append(ai_response.content)

            if has_text:
                ai_generated_text = ai_response.text.strip()
            last_attempt_had_tool_calls_no_text = (
                len(ai_response.function_calls) > 0 and not has_text
            )

            if len(ai_response.function_calls) > 0:
                function_response_parts = self._process_function_calls(
                    client=client,
                    client_lead_fields=client_lead_fields,
                    function_calls=ai_response.function_calls,
                    tool_state=tool_state,
                    offered_image_product_ids=offered_image_product_ids,
                )
                if len(function_response_parts) > 0:
                    conversation_contents.append({"role": "user", "parts": function_response_parts})

            if not will_continue:
                break

        # Synthesis pass: loop ended on unanswered tool calls.
        if last_attempt_had_tool_calls_no_text:
            synthesis = self._generate_ai_response_with_timeout(
                system_prompt=system_prompt,
                client_id=client.id,
                conversation_contents=conversation_contents,
                tools=tools,
                force_text_reply=True,
            )
            conversation_contents.append(synthesis.content)
            if synthesis.text.strip():
                ai_generated_text = synthesis.text.strip()

        return ai_generated_text

    # -------------------------------------------------------------- comments
    def process_incoming_comment(self, provider: Any, comment: IncomingComment) -> bool:
        if not getattr(provider, "reply_to_comment", None):
            return False

        claimed = self.dependencies.webhook_idempotency_repository.claim_message_id(
            message_id=comment.comment_id,
            channel_type=comment.channel,
            channel_identifier=comment.channel_identifier,
        )
        if not claimed:
            logger.info(
                "Skipping duplicate comment webhook",
                {"channelType": comment.channel, "commentId": comment.comment_id},
            )
            return False

        resolved_channel = self.dependencies.channel_resolution_service.resolve_incoming_channel(
            IncomingMessage(
                channel=comment.channel,
                external_user_id=comment.from_user_id,
                external_message_id=comment.comment_id,
                channel_identifier=comment.channel_identifier,
                page_id=comment.channel_identifier,
                text=comment.text,
                timestamp=comment.timestamp,
                raw_payload=comment.raw_payload,
            )
        )

        # The business's own comments come back through the same webhook —
        # replying would loop forever.
        if (
            comment.from_user_id == resolved_channel.external_id
            or comment.from_user_id == resolved_channel.page_id
        ):
            return False

        client = self.dependencies.client_repository.find_by_id(resolved_channel.client_id)
        if client is None or client.status != ClientStatus.ENABLED:
            return False
        if not client.features.bot_enabled or not client.features.comment_replies_enabled:
            return False

        public_reply = self.dependencies.ai_response_service.generate_text(
            prompt=build_comment_reply_prompt(
                business_name=client.business_name,
                business_type=client.business_type,
                comment_text=comment.text,
                commenter_username=comment.from_username,
            ),
            max_output_tokens=120,
            client_id=client.id,
        ).strip()

        if not public_reply:
            logger.warning(
                "comment_reply_generation_empty",
                {"clientId": client.id, "commentId": comment.comment_id},
            )
            return False

        provider.reply_to_comment(
            access_token=resolved_channel.access_token,
            comment_id=comment.comment_id,
            message=public_reply,
        )
        logger.info(
            "comment_public_reply_sent",
            {
                "clientId": client.id,
                "commentId": comment.comment_id,
                "mediaId": comment.media_id,
                "reply": public_reply,
            },
        )

        # Private DM only on buying interest — one private reply per comment, so
        # a failure here must not fail the already-sent public reply.
        if getattr(provider, "send_private_reply_to_comment", None) and PURCHASE_INTENT_REGEX.search(
            comment.text
        ):
            try:
                private_reply = self.dependencies.ai_response_service.generate_text(
                    prompt=build_comment_private_reply_prompt(
                        business_name=client.business_name,
                        business_type=client.business_type,
                        comment_text=comment.text,
                        commenter_username=comment.from_username,
                    ),
                    max_output_tokens=150,
                    client_id=client.id,
                ).strip()

                if private_reply:
                    provider.send_private_reply_to_comment(
                        access_token=resolved_channel.access_token,
                        channel_identifier=resolved_channel.external_id,
                        comment_id=comment.comment_id,
                        message=private_reply,
                    )
                    logger.info(
                        "comment_private_reply_sent",
                        {"clientId": client.id, "commentId": comment.comment_id},
                    )
            except Exception as error:  # noqa: BLE001
                log_error(
                    "comment_private_reply_failed",
                    {"clientId": client.id, "commentId": comment.comment_id},
                    error,
                )

        return True

    # --------------------------------------------------------------- helpers
    def _normalize_incoming(
        self, incoming: IncomingMessage, resolved_channel: ResolvedChannel
    ) -> NormalizedIncomingMessage:
        return NormalizedIncomingMessage(
            client_id=resolved_channel.client_id,
            channel_id=resolved_channel.channel_id,
            channel_type=resolved_channel.channel_type,
            external_user_id=incoming.external_user_id,
            external_message_id=incoming.external_message_id,
            page_id=incoming.page_id,
            text=incoming.text,
            story_reply=incoming.story_reply if incoming.story_reply is not None else None,
            timestamp=incoming.timestamp,
            raw_payload=incoming.raw_payload,
        )

    def _reply_voice_disabled(
        self, *, provider: Any, resolved_channel: ResolvedChannel, incoming: IncomingMessage
    ) -> None:
        conversation = self.dependencies.conversation_repository.find_or_create_by_external_user(
            client_id=resolved_channel.client_id,
            client_channel_id=resolved_channel.channel_id,
            channel=resolved_channel.channel_type,
            external_user_id=incoming.external_user_id,
        )
        self.dependencies.message_repository.append(
            conversation_id=conversation.id,
            client_id=resolved_channel.client_id,
            channel=resolved_channel.channel_type,
            direction=MessageDirection.INBOUND,
            external_message_id=incoming.external_message_id,
            text="[voice message]",
            metadata={
                "isVoiceMessage": True,
                "audioUrl": incoming.audio_url,
                "voiceDisabled": True,
            },
        )
        provider.send_message(
            access_token=resolved_channel.access_token,
            channel_identifier=resolved_channel.external_id,
            to=incoming.external_user_id,
            page_id=resolved_channel.page_id
            if resolved_channel.page_id is not None
            else incoming.page_id,
            message=_VOICE_DISABLED_MESSAGE,
        )
        self.dependencies.message_repository.append(
            conversation_id=conversation.id,
            client_id=resolved_channel.client_id,
            channel=resolved_channel.channel_type,
            direction=MessageDirection.OUTBOUND,
            external_message_id=None,
            text=_VOICE_DISABLED_MESSAGE,
            metadata={},
        )
        # Appending doesn't bump conversations.updated_at, and this path returns
        # early — bump it so the 24h rollover clock doesn't reset an active convo.
        self.dependencies.conversation_repository.update_state(
            conversation.id, conversation.state
        )

    def _check_monthly_message_limit(self, client: Client) -> None:
        limit = client.features.monthly_message_limit
        if not limit:
            return
        try:
            now = datetime.now(timezone.utc)
            # Match JS `new Date(Date.UTC(y, m, 1)).toISOString()` exactly,
            # including the `.000Z` milliseconds.
            month_start_iso = datetime(now.year, now.month, 1, tzinfo=timezone.utc).strftime(
                "%Y-%m-%dT%H:%M:%S.000Z"
            )
            count = self.dependencies.message_repository.count_inbound_since(
                client.id, month_start_iso
            )
            # Fire once: only on the message that crosses the line.
            if count == limit + 1:
                logger.warning(
                    "monthly_message_limit_exceeded",
                    {"clientId": client.id, "limit": limit, "count": count},
                )
                self.dependencies.notification_provider.notify_owner(
                    client=client,
                    subject=f"Monthly message limit reached: {client.business_name}",
                    body=(
                        f"{client.business_name} has passed its plan limit of {limit} "
                        f"customer messages this month (now at {count}). "
                        "The bot is still replying normally — this is a heads-up to review the plan."
                    ),
                )
        except Exception as error:  # noqa: BLE001
            log_error("monthly_message_limit_check_failed", {"clientId": client.id}, error)

    def _transcribe_incoming_audio(self, audio_url: str, client_id: str | None = None) -> str:
        response = httpx.get(audio_url)
        if not response.is_success:
            raise AppError(
                f"Failed to download voice message: {response.status_code}",
                502,
                "AUDIO_DOWNLOAD_FAILED",
            )
        mime_type = _resolve_audio_mime_type(response.headers.get("content-type"), audio_url)
        transcript = self.dependencies.ai_response_service.transcribe_audio(
            audio_base64=base64.b64encode(response.content).decode("ascii"),
            mime_type=mime_type,
            client_id=client_id,
        )
        return transcript if len(transcript) > 0 else "[Voice message could not be transcribed]"

    def _generate_ai_response_with_timeout(
        self,
        *,
        system_prompt: str,
        client_id: str,
        conversation_contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        force_text_reply: bool = False,
    ) -> Any:
        # FLAG: the TS wraps this in a 25s AbortController that aborts the fetch
        # and throws "AI_TIMEOUT". The sync port does not hard-enforce the
        # deadline here; any provider error/timeout still propagates to the
        # AI-failure fallback (same observable outcome). Wiring the deadline to
        # the provider's HTTP timeout is deferred.
        _ = _AI_TIMEOUT_MS
        return self.dependencies.ai_response_service.generate_with_tools(
            system_prompt=system_prompt,
            client_id=client_id,
            conversation_contents=conversation_contents,
            tools=tools,
            force_text_reply=force_text_reply,
        )

    def _create_initial_tool_state(
        self,
        lead_data: dict[str, Any],
        client_lead_fields: list[Any],
        active_products: list[ActiveConversationProduct],
    ) -> ToolState:
        product_field = find_likely_product_lead_field(client_lead_fields)
        if not product_field:
            logger.warning(
                "No obvious product lead field configured; product-name normalization is heuristic-disabled",
                {"clientLeadFieldKeys": [f.field_key for f in client_lead_fields]},
            )

        return ToolState(
            lead_data=dict(lead_data),
            active_products=list(active_products),
            ask_image_product_ids=[],
            send_image_product_ids=[],
            send_images_requested=False,
            action=None,
            escalate_to_human=False,
            product_field_key=product_field.field_key if product_field else None,
            order_confirmed=False,
        )

    def _build_conversation_contents(self, history: list[Any]) -> list[dict[str, Any]]:
        return [
            {
                "role": "user" if message.direction == MessageDirection.INBOUND else "model",
                "parts": [{"text": message.text}],
            }
            for message in history
        ]

    def _process_function_calls(
        self,
        *,
        client: Client,
        client_lead_fields: list[Any],
        function_calls: list[dict[str, Any]],
        tool_state: ToolState,
        offered_image_product_ids: list[str],
    ) -> list[dict[str, Any]]:
        responses: list[dict[str, Any]] = []

        for function_call in function_calls:
            name = function_call["name"]
            args = function_call["args"]
            call_id = function_call.get("id")

            if name == "search_products":
                payload = self._handle_search_products(args, client.id, tool_state)
            elif name == "list_available_products":
                payload = self._handle_list_available_products(client.id)
                tool_state.action = "BROWSE_CATALOG"
            elif name == "save_lead_info":
                payload = self._handle_save_lead_info(args, client_lead_fields, tool_state)
            elif name == "update_conversation_action":
                payload = self._handle_update_conversation_action(
                    args, client.id, client_lead_fields, tool_state, offered_image_product_ids
                )
            else:
                payload = {"ok": False, "error": f"Unsupported function: {name}"}

            logger.info(
                "tool_call_detail",
                {
                    "clientId": client.id,
                    "name": name,
                    "args": args,
                    "result": payload,
                    "offeredImageProductIds": offered_image_product_ids,
                    "activeProductIds": [p.id for p in tool_state.active_products],
                    "sendImageProductIds": list(tool_state.send_image_product_ids),
                },
            )

            function_response: dict[str, Any] = {"name": name, "response": {"result": payload}}
            if call_id is not None:
                function_response["id"] = call_id
            responses.append({"functionResponse": function_response})

        return responses

    def _handle_search_products(
        self, args: dict[str, Any], client_id: str, tool_state: ToolState
    ) -> dict[str, Any]:
        query = args["query"].strip() if isinstance(args.get("query"), str) else ""
        if not query:
            return {"ok": False, "error": "Missing query"}

        attributes = self._parse_attributes_json(args.get("attributes_json"))

        try:
            products = self.dependencies.product_provider.search_products(
                client_id=client_id,
                query=query,
                limit=8,
                attributes=attributes if attributes is not None else None,
            )
        except Exception as error:  # noqa: BLE001
            # A search infra failure must NOT be reported as an empty catalog.
            log_error("search_products_tool_failed", {"clientId": client_id, "query": query}, error)
            return {
                "ok": False,
                "error": "Product search is temporarily unavailable. Ask the customer to try again shortly.",
            }
        tool_state.active_products = [self._to_active_conversation_product(p) for p in products]

        return {
            "ok": True,
            "query": query,
            "products": [to_model_product(p) for p in tool_state.active_products],
        }

    def _parse_attributes_json(self, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, str) or not raw.strip():
            return None
        try:
            return coerce_attribute_filter_values(json.loads(raw))
        except (ValueError, TypeError):
            # Malformed JSON from the model — ignore; the text query still works.
            return None

    def _handle_list_available_products(self, client_id: str) -> dict[str, Any]:
        products = self.dependencies.product_repository.list_available_names(client_id)
        return {"ok": True, "product_names": [p["name"] for p in products]}

    def _handle_save_lead_info(
        self, args: dict[str, Any], client_lead_fields: list[Any], tool_state: ToolState
    ) -> dict[str, Any]:
        field_map = {f.field_key: f for f in client_lead_fields}
        saved: dict[str, Any] = {}

        for field_key, raw_value in args.items():
            field_def = field_map.get(field_key)
            if not field_def:
                continue

            sanitized_value = self._coerce_lead_field_value(field_def, raw_value)
            if sanitized_value is _UNSET:
                continue

            if (
                tool_state.product_field_key
                and normalize_field_key(tool_state.product_field_key) == normalize_field_key(field_key)
                and isinstance(sanitized_value, str)
            ):
                resolved_value = self._resolve_known_active_product_name(
                    sanitized_value, tool_state.active_products
                )
                tool_state.lead_data[field_key] = (
                    resolved_value if resolved_value is not None else sanitized_value
                )
                saved[field_key] = (
                    resolved_value if resolved_value is not None else sanitized_value
                )
                continue

            tool_state.lead_data[field_key] = sanitized_value
            saved[field_key] = sanitized_value

        return {"ok": True, "saved": saved}

    def _handle_update_conversation_action(
        self,
        args: dict[str, Any],
        client_id: str,
        client_lead_fields: list[Any],
        tool_state: ToolState,
        offered_image_product_ids: list[str],
    ) -> dict[str, Any]:
        action = args["action"] if isinstance(args.get("action"), str) else None
        requested_product_ids = (
            [v for v in args["product_ids"] if isinstance(v, str)]
            if isinstance(args.get("product_ids"), list)
            else []
        )
        valid_product_ids = [v for v in requested_product_ids if _UUID_REGEX.match(v)]

        if not action:
            return {"ok": False, "error": "Missing action"}

        tool_state.action = action

        if len(valid_product_ids) > 0:
            resolved_products = self._resolve_products_for_image_action(
                client_id, tool_state.active_products, valid_product_ids
            )
            if len(resolved_products) > 0:
                existing_ids = {p.id for p in tool_state.active_products}
                for product in resolved_products:
                    if product.id not in existing_ids:
                        tool_state.active_products.append(product)

        if action == "ASK_IMAGES":
            for product_id in valid_product_ids:
                if product_id not in offered_image_product_ids:
                    _add_unique(tool_state.ask_image_product_ids, product_id)
        elif action == "SEND_IMAGES":
            tool_state.send_images_requested = True
            for product_id in valid_product_ids:
                _add_unique(tool_state.send_image_product_ids, product_id)
        elif action == "ESCALATE_TO_HUMAN":
            tool_state.escalate_to_human = True
        elif action == "CONFIRM_ORDER":
            missing_fields = [
                f
                for f in client_lead_fields
                if f.is_required and not has_lead_value(tool_state.lead_data, f.field_key)
            ]
            if len(missing_fields) > 0:
                return {
                    "ok": True,
                    "action": action,
                    "confirmed": False,
                    "missing_fields": [f.label for f in missing_fields],
                }
            tool_state.order_confirmed = True
            return {"ok": True, "action": action, "confirmed": True}
        elif action == "BROWSE_CATALOG":
            pass

        return {"ok": True, "action": action, "product_ids": valid_product_ids}

    def _collect_product_images(self, products: list[ActiveConversationProduct]) -> list[str]:
        flattened: list[str] = []
        for product in products:
            flattened.extend((product.image_urls or [])[:_MAX_IMAGES_PER_PRODUCT])
        return flattened[:_MAX_IMAGES_TOTAL]

    def _resolve_products_for_image_action(
        self, client_id: str, active_products: list[ActiveConversationProduct], product_ids: list[str]
    ) -> list[ActiveConversationProduct]:
        if len(product_ids) == 0:
            return []

        active_products_by_id = {p.id: p for p in active_products}
        missing_ids = [pid for pid in product_ids if pid not in active_products_by_id]

        if len(missing_ids) > 0:
            loaded_products = self.dependencies.product_repository.list_available_by_ids(
                client_id, missing_ids
            )
            for product in loaded_products:
                active_products_by_id[product.id] = self._to_active_conversation_product(product)

        products = [
            active_products_by_id[pid]
            for pid in product_ids
            if pid in active_products_by_id
        ]

        return [p for p in products if (p.image_urls and len(p.image_urls) > 0)]

    def _build_persisted_lead_data(
        self, lead_data: dict[str, Any], client_lead_fields: list[Any]
    ) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for field_def in client_lead_fields:
            value = read_lead_value(lead_data, field_def.field_key)
            if isinstance(value, str) and len(value.strip()) == 0:
                continue
            if value is not None:
                out[field_def.field_key] = value
        return out

    def _coerce_lead_field_value(self, field_def: Any, value: Any) -> Any:
        field_type = field_def.field_type
        if field_type == "number":
            if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
                return _js_number(value)
            if isinstance(value, str) and len(value.strip()) > 0:
                try:
                    parsed = float(value.strip())
                except ValueError:
                    return _UNSET
                return _js_number(parsed) if math.isfinite(parsed) else _UNSET
            return _UNSET
        if field_type == "boolean":
            if isinstance(value, bool):
                return value
            if isinstance(value, str):
                normalized = value.strip().lower()
                if normalized == "true":
                    return True
                if normalized == "false":
                    return False
            return _UNSET
        # date / text / default
        if isinstance(value, str):
            return value.strip()
        if isinstance(value, (int, float, bool)):
            return _js_string(value)
        return _UNSET

    def _resolve_known_active_product_name(
        self, candidate: str, active_products: list[ActiveConversationProduct]
    ) -> str | None:
        candidate_tokens = self._tokenize_for_comparison(candidate)
        if len(candidate_tokens) == 0:
            return None

        best_match: tuple[str, float] | None = None
        for product in active_products:
            product_tokens = set(
                self._tokenize_for_comparison(f"{product.name} {product.category or ''}")
            )
            overlap = len([t for t in candidate_tokens if t in product_tokens])
            if overlap == 0:
                continue
            score = overlap / max(len(candidate_tokens), len(product_tokens), 1)
            if best_match is None or score > best_match[1]:
                best_match = (product.name, score)

        return best_match[0] if best_match and best_match[1] >= 0.34 else None

    def _to_active_conversation_product(self, product: Product) -> ActiveConversationProduct:
        return ActiveConversationProduct(
            id=product.id,
            name=product.name,
            price=product.price if product.price is not None else None,
            category=product.category if product.category is not None else None,
            product_type=product.product_type if product.product_type is not None else None,
            description=product.description if product.description is not None else None,
            metadata=product.metadata if product.metadata is not None else {},
            image_urls=product.image_urls if product.image_urls is not None else [],
        )

    def _tokenize_for_comparison(self, value: str) -> list[str]:
        lowered = re.sub(r"[^a-z0-9]+", " ", value.lower())
        return [token for token in (t.strip() for t in lowered.split()) if len(token) > 1]


def _resolve_image_mime_type(content_type_header: str | None, image_url: str) -> str:
    normalized = (
        content_type_header.split(";", 1)[0].strip().lower() if content_type_header else None
    )
    if normalized and normalized.startswith("image/"):
        return normalized

    lowercase_url = image_url.lower()
    if ".png" in lowercase_url:
        return "image/png"
    if ".webp" in lowercase_url:
        return "image/webp"
    if ".gif" in lowercase_url:
        return "image/gif"
    if ".heic" in lowercase_url or ".heif" in lowercase_url:
        return "image/heic"
    return "image/jpeg"


def _resolve_audio_mime_type(content_type_header: str | None, audio_url: str) -> str:
    normalized = (
        content_type_header.split(";", 1)[0].strip().lower() if content_type_header else None
    )
    if normalized and normalized.startswith("audio/"):
        return normalized

    lowercase_url = audio_url.lower()
    if ".ogg" in lowercase_url or ".oga" in lowercase_url:
        return "audio/ogg"
    if ".m4a" in lowercase_url or ".mp4" in lowercase_url or ".aac" in lowercase_url:
        return "audio/mp4"
    if ".mp3" in lowercase_url:
        return "audio/mpeg"
    if ".wav" in lowercase_url:
        return "audio/wav"
    if ".webm" in lowercase_url:
        return "audio/webm"
    return "audio/mp4"
