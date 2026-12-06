"""Async debounce/merge coordinator for incoming DM messages — NEW, not in the
ported TS source.

Message webhooks are individually delivered (one HTTP POST per event, in
practice), but a customer typing "hey do u have this" and following up with a
photo 2s later should resolve to ONE turn, not two separate replies. This
module sits ABOVE the fully synchronous `WebhookService` and is the only async,
stateful piece in the codebase: a per-customer rolling debounce buffer.

Design, matched to how this is actually deployed (confirmed explicitly, not
assumed): a single process; it's fine to lose an in-flight batch on a crash or
restart; Meta wants a fast ack so this must run detached from the request.

  * In-memory only — a dict keyed by `(channel_id, external_user_id)`. No
    Redis/DB persistence; a process restart silently drops any in-flight
    batch. This does NOT generalize to multiple replicas/workers — two
    messages from the same customer could land on different processes and
    never merge. Revisit if/when this deploys as more than one instance.
  * Rolling window: each new message for an existing pending batch CANCELS and
    reschedules the flush timer, so a burst of messages keeps extending the
    window until DEBOUNCE_SECONDS of silence.
  * The image-embedding + vector search for a photo (`WebhookService.
    search_products_for_image`) starts the INSTANT that message is ingested,
    as a background task — running in parallel with the rest of the debounce
    window, not after it. By the time the buffer flushes, that work has
    usually already finished; the flush just awaits the task.
  * All calls into the (sync, blocking) WebhookService go through
    `asyncio.to_thread`, matching the existing route-level `run_in_threadpool`
    convention — the event loop is never blocked by a Supabase/Gemini/httpx
    call.
  * Comments are unaffected by any of this — no debounce, each is processed
    immediately (still off-loaded to a thread, since `process_incoming_comment`
    is sync/blocking too).
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

from app.domain.entities import IncomingMessage
from app.logging_config import log_error
from app.services.webhook_service import ImageSearchResult, PendingTurn, WebhookService

DEBOUNCE_SECONDS = 5.0


@dataclass
class _Batch:
    pending: PendingTurn
    image_tasks: "list[asyncio.Task[ImageSearchResult]]" = field(default_factory=list)
    flush_task: "asyncio.Task[None] | None" = None


class WebhookMessageBuffer:
    def __init__(self, service: WebhookService, *, debounce_seconds: float = DEBOUNCE_SECONDS) -> None:
        self._service = service
        self._debounce_seconds = debounce_seconds
        self._batches: dict[str, _Batch] = {}

    async def handle_payload(self, payload: Any, providers: list[Any]) -> None:
        """Entry point for one webhook delivery: replies to any comments
        immediately (unaffected by debouncing), then ingests every message,
        each of which either joins an existing pending batch or starts a new
        one and (re)schedules its flush."""
        for provider in providers:
            parse_comments = getattr(provider, "parse_comment_webhook", None)
            for comment in (parse_comments(payload) if parse_comments else []):
                try:
                    await asyncio.to_thread(self._service.process_incoming_comment, provider, comment)
                except Exception as error:  # noqa: BLE001
                    log_error(
                        "comment_processing_failed",
                        {
                            "channel_type": comment.channel,
                            "comment_id": comment.comment_id,
                            "channel_identifier": comment.channel_identifier,
                        },
                        error,
                    )

            for incoming in provider.parse_webhook(payload):
                await self.ingest(provider, incoming)

    async def ingest(self, provider: Any, incoming: IncomingMessage) -> None:
        result = await asyncio.to_thread(self._service.ingest_message, provider, incoming)
        if result is None:
            return

        key = f"{result.resolved_channel.channel_id}:{result.incoming.external_user_id}"
        batch = self._batches.get(key)
        if batch is None:
            batch = _Batch(
                pending=PendingTurn(
                    resolved_channel=result.resolved_channel,
                    client=result.client,
                    conversation_id=result.conversation_id,
                    provider=provider,
                    external_user_id=result.incoming.external_user_id,
                    page_id=result.incoming.page_id,
                )
            )
            self._batches[key] = batch

        if result.text_contribution:
            batch.pending.texts.append(result.text_contribution)
        if result.has_story_reply:
            batch.pending.has_story_reply = True
        if incoming.external_message_id:
            batch.pending.claimed_message_ids.append(incoming.external_message_id)

        # Every image in a batch gets its own eager search (started the instant
        # each one is ingested, not just the first) — a customer sending 2-3
        # angles of one item, or two different products in one burst, should
        # surface every match. Results are merged/deduped by product id at
        # flush time (see `_merge_image_candidates` in webhook_service.py).
        if incoming.image_url:
            batch.pending.has_image = True
            batch.image_tasks.append(
                asyncio.create_task(
                    asyncio.to_thread(self._service.search_products_for_image, result.client, incoming)
                )
            )

        if batch.flush_task is not None:
            batch.flush_task.cancel()
        batch.flush_task = asyncio.create_task(self._flush_after_delay(key))

    async def _flush_after_delay(self, key: str) -> None:
        try:
            await asyncio.sleep(self._debounce_seconds)
        except asyncio.CancelledError:
            return  # superseded by a newer message resetting the window

        batch = self._batches.pop(key, None)
        if batch is None:
            return

        # Any single image search failing is treated as a hard failure for the
        # whole turn (same as the single-image case) rather than silently
        # dropping that photo's candidates — captures the FIRST error only.
        image_results: list[ImageSearchResult] = []
        image_error: Exception | None = None
        for task in batch.image_tasks:
            try:
                image_results.append(await task)
            except Exception as error:  # noqa: BLE001
                image_error = image_error or error

        await asyncio.to_thread(
            self._service.generate_and_send_reply, batch.pending, image_results, image_error
        )
