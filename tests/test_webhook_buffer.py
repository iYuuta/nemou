"""NEW tests for WebhookMessageBuffer — the async debounce/merge coordinator.

Not a port (no TS equivalent). Uses a FakeService double (not the real
WebhookService) so these tests isolate the buffer's own orchestration logic —
rolling timer reset, eager image-task kickoff, and flush dispatch — from the
WebhookService's business logic (already covered in test_webhook_service.py).
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

from app.domain.entities import (
    BusinessType,
    ChannelType,
    Client,
    ClientFeatures,
    ClientStatus,
    IncomingMessage,
    ResolvedChannel,
)
from app.services.webhook_buffer import WebhookMessageBuffer
from app.services.webhook_service import ImageSearchResult, IngestResult


def _client() -> Client:
    return Client(
        id="client-1",
        business_name="Acme",
        business_type=BusinessType.CLOTHING,
        features=ClientFeatures(
            bot_enabled=True, voice_enabled=True, comment_replies_enabled=True,
            story_reply_enabled=False, monthly_message_limit=None,
        ),
        status=ClientStatus.ENABLED,
        human_handoff_method="email",
        owner_id="o", owner_email="o@x.com", owner_phone="0",
    )


def _resolved() -> ResolvedChannel:
    return ResolvedChannel(
        client_id="client-1", channel_id="chan-1", channel_type=ChannelType.INSTAGRAM,
        access_token="tok", external_id="PAGE_1", page_id="PAGE_1",
    )


def _msg(text="hi", *, mid="m1", image=None) -> IncomingMessage:
    return IncomingMessage(
        channel=ChannelType.INSTAGRAM, external_user_id="CUST", external_message_id=mid,
        channel_identifier="PAGE_1", text=text, timestamp="t", raw_payload={},
        page_id="PAGE_1", image_url=image,
    )


def _ingest_result(incoming: IncomingMessage, *, text_contribution: str | None) -> IngestResult:
    return IngestResult(
        incoming=incoming, resolved_channel=_resolved(), client=_client(),
        conversation_id="conv-1", text_contribution=text_contribution, has_story_reply=False,
    )


class FakeProvider:
    def parse_webhook(self, payload: Any) -> list[Any]:
        return []

    def parse_comment_webhook(self, payload: Any) -> list[Any]:
        return []


class FakeService:
    def __init__(self) -> None:
        self.ingest_calls: list[IncomingMessage] = []
        self.image_search_calls: list[IncomingMessage] = []
        self.flush_calls: list[SimpleNamespace] = []
        self._ingest_map: dict[int, IngestResult | None] = {}
        self._image_map: dict[int, ImageSearchResult | Exception] = {}

    def set_ingest(self, incoming: IncomingMessage, result: IngestResult | None) -> None:
        self._ingest_map[id(incoming)] = result

    def set_image_result(self, incoming: IncomingMessage, result: ImageSearchResult | Exception) -> None:
        self._image_map[id(incoming)] = result

    def process_incoming_comment(self, provider: Any, comment: Any) -> bool:
        return True

    def ingest_message(self, provider: Any, incoming: IncomingMessage) -> IngestResult | None:
        self.ingest_calls.append(incoming)
        return self._ingest_map.get(id(incoming))

    def search_products_for_image(self, client: Client, incoming: IncomingMessage) -> ImageSearchResult:
        self.image_search_calls.append(incoming)
        result = self._image_map.get(id(incoming))
        if isinstance(result, Exception):
            raise result
        assert result is not None
        return result

    def generate_and_send_reply(self, pending, image_search_results, image_search_error) -> None:
        self.flush_calls.append(
            SimpleNamespace(
                pending=pending,
                image_search_results=image_search_results,
                image_search_error=image_search_error,
            )
        )


# --- tests -------------------------------------------------------------------


async def test_single_message_flushes_after_debounce_window():
    service = FakeService()
    incoming = _msg("hello")
    service.set_ingest(incoming, _ingest_result(incoming, text_contribution="hello"))
    buf = WebhookMessageBuffer(service, debounce_seconds=0.02)

    await buf.ingest(FakeProvider(), incoming)
    assert service.flush_calls == []  # still within the window

    await asyncio.sleep(0.05)
    assert len(service.flush_calls) == 1
    assert service.flush_calls[0].pending.texts == ["hello"]
    assert service.flush_calls[0].pending.claimed_message_ids == ["m1"]


async def test_rolling_window_merges_burst_into_one_flush():
    service = FakeService()
    text_msg = _msg("hey do u have this", mid="m1")
    image_msg = _msg("", mid="m2", image="http://img/x.jpg")
    service.set_ingest(text_msg, _ingest_result(text_msg, text_contribution="hey do u have this"))
    service.set_ingest(image_msg, _ingest_result(image_msg, text_contribution=None))
    image_result = ImageSearchResult(image_base64="Zm9v", mime_type="image/jpeg", candidates=[])
    service.set_image_result(image_msg, image_result)

    buf = WebhookMessageBuffer(service, debounce_seconds=0.03)
    provider = FakeProvider()

    await buf.ingest(provider, text_msg)
    await asyncio.sleep(0.01)  # well within the window
    await buf.ingest(provider, image_msg)

    # Not flushed yet — the second message reset the rolling window.
    await asyncio.sleep(0.015)
    assert service.flush_calls == []

    await asyncio.sleep(0.03)
    assert len(service.flush_calls) == 1
    call = service.flush_calls[0]
    # A bare image contributes no text of its own to the merge.
    assert call.pending.texts == ["hey do u have this"]
    assert call.pending.has_image is True
    assert call.image_search_results == [image_result]
    assert call.pending.claimed_message_ids == ["m1", "m2"]


async def test_image_search_starts_immediately_not_at_flush():
    service = FakeService()
    incoming = _msg("", mid="m1", image="http://img/x.jpg")
    service.set_ingest(incoming, _ingest_result(incoming, text_contribution=None))
    service.set_image_result(
        incoming, ImageSearchResult(image_base64="Zm9v", mime_type="image/jpeg", candidates=[])
    )
    buf = WebhookMessageBuffer(service, debounce_seconds=1.0)  # long window

    await buf.ingest(FakeProvider(), incoming)
    await asyncio.sleep(0.01)  # background task gets a chance to run

    assert service.image_search_calls == [incoming]
    assert service.flush_calls == []  # nowhere near the 1s flush yet


async def test_every_image_in_a_burst_gets_its_own_search_and_results_merge():
    # A customer sending 2-3 angles of one item, or two different products in
    # one burst, should have EVERY photo searched (not just the first) — the
    # merged/deduped candidate union is WebhookService's job
    # (_merge_image_candidates); the buffer's job is just gathering every
    # per-image result and handing the list over.
    service = FakeService()
    first = _msg("", mid="m1", image="http://img/1.jpg")
    second = _msg("", mid="m2", image="http://img/2.jpg")
    service.set_ingest(first, _ingest_result(first, text_contribution=None))
    service.set_ingest(second, _ingest_result(second, text_contribution=None))
    result_1 = ImageSearchResult(image_base64="Zm9v", mime_type="image/jpeg", candidates=[])
    result_2 = ImageSearchResult(image_base64="YmFy", mime_type="image/png", candidates=[])
    service.set_image_result(first, result_1)
    service.set_image_result(second, result_2)
    buf = WebhookMessageBuffer(service, debounce_seconds=0.02)
    provider = FakeProvider()

    await buf.ingest(provider, first)
    await buf.ingest(provider, second)
    await asyncio.sleep(0.05)

    assert service.image_search_calls == [first, second]
    assert len(service.flush_calls) == 1
    assert service.flush_calls[0].image_search_results == [result_1, result_2]


async def test_image_search_error_surfaces_at_flush_not_raised():
    service = FakeService()
    incoming = _msg("", mid="m1", image="http://img/x.jpg")
    service.set_ingest(incoming, _ingest_result(incoming, text_contribution=None))
    boom = RuntimeError("download failed")
    service.set_image_result(incoming, boom)
    buf = WebhookMessageBuffer(service, debounce_seconds=0.01)

    await buf.ingest(FakeProvider(), incoming)
    await asyncio.sleep(0.05)

    assert len(service.flush_calls) == 1
    assert service.flush_calls[0].image_search_error is boom
    assert service.flush_calls[0].image_search_results == []


async def test_ingest_returning_none_never_buffers_or_flushes():
    service = FakeService()
    incoming = _msg("dup", mid="m1")
    service.set_ingest(incoming, None)  # duplicate/disabled/etc.
    buf = WebhookMessageBuffer(service, debounce_seconds=0.01)

    await buf.ingest(FakeProvider(), incoming)
    await asyncio.sleep(0.03)

    assert service.flush_calls == []


async def test_different_customers_get_independent_batches():
    service = FakeService()
    a = IncomingMessage(
        channel=ChannelType.INSTAGRAM, external_user_id="CUST_A", external_message_id="a1",
        channel_identifier="PAGE_1", text="hi", timestamp="t", raw_payload={}, page_id="PAGE_1",
    )
    b = IncomingMessage(
        channel=ChannelType.INSTAGRAM, external_user_id="CUST_B", external_message_id="b1",
        channel_identifier="PAGE_1", text="hey", timestamp="t", raw_payload={}, page_id="PAGE_1",
    )
    service.set_ingest(a, _ingest_result(a, text_contribution="hi"))
    service.set_ingest(b, _ingest_result(b, text_contribution="hey"))
    buf = WebhookMessageBuffer(service, debounce_seconds=0.02)
    provider = FakeProvider()

    await buf.ingest(provider, a)
    await buf.ingest(provider, b)
    await asyncio.sleep(0.05)

    assert len(service.flush_calls) == 2
    texts = sorted(call.pending.texts[0] for call in service.flush_calls)
    assert texts == ["hey", "hi"]


async def test_handle_payload_processes_comments_immediately():
    processed: list[str] = []

    class CommentProvider(FakeProvider):
        def parse_comment_webhook(self, payload: Any) -> list[Any]:
            return [SimpleNamespace(channel=ChannelType.INSTAGRAM, comment_id="c1", channel_identifier="PAGE_1")]

    service = FakeService()
    service.process_incoming_comment = lambda provider, comment: processed.append(comment.comment_id) or True
    buf = WebhookMessageBuffer(service, debounce_seconds=0.01)

    await buf.handle_payload({}, [CommentProvider()])

    assert processed == ["c1"]
    assert service.flush_calls == []


async def test_handle_payload_comment_error_is_caught_not_raised():
    class CommentProvider(FakeProvider):
        def parse_comment_webhook(self, payload: Any) -> list[Any]:
            return [SimpleNamespace(channel=ChannelType.INSTAGRAM, comment_id="c1", channel_identifier="PAGE_1")]

    service = FakeService()

    def boom(provider: Any, comment: Any) -> bool:
        raise RuntimeError("comment reply failed")

    service.process_incoming_comment = boom
    buf = WebhookMessageBuffer(service, debounce_seconds=0.01)

    await buf.handle_payload({}, [CommentProvider()])  # must not raise
