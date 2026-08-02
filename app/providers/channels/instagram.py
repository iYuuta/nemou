"""Port of providers/channels/instagram-provider.ts.

Covers `parseWebhook` (DM/messaging events), `parseCommentWebhook` (comment
`changes`), and the outbound methods `sendMessage`/`replyToComment`/
`sendPrivateReplyToComment` (all synchronous httpx calls against the
Instagram Graph API, retried via `app.lib.retry.with_retry`).

Faithfulness details preserved from the TS (inbound parsing):
- `object` must be "instagram" or "page" for DMs; comments require "instagram".
- Per-event Instagram detection: object=="instagram", or platform=="instagram",
  or (object=="page" and entryPageId && recipientId && entryPageId!=recipientId).
- externalId = recipientId ?? entryPageId ; pageId = entryPageId ?? recipientId
  (nullish coalescing — falls back only on missing/None, NOT on empty string).
- First "audio"/"image" attachment wins; `reply_to.story` -> story_reply.
- Loop prevention: drop events where `from == externalId or from == pageId`.
- Keep only events with externalId AND pageId AND from AND (text|audio|image),
  using JS truthiness (empty-string id -> dropped).
- Message timestamp is epoch **milliseconds**; comment `entry.time` is epoch
  **seconds** (hence *1000). Falsy timestamp (incl. 0) -> now(), matching JS.

Outbound, FLAGGED faithfully-preserved quirk: `send_message`'s error-body
parse is NOT guarded (a non-JSON error response raises a JSON-decode error
that masks the intended `INSTAGRAM_SEND_FAILED` AppError) — this is a latent
bug in the TS source (`response.json()` with no `.catch()`), reproduced as-is
per the "note, don't silently fix" working agreement. `reply_to_comment` /
`send_private_reply_to_comment` DO guard it (`.catch(() => null)` in the
source), so those two degrade to logging `None` instead.
"""

from __future__ import annotations

import time
from typing import Any

import httpx

from app.domain.entities import ChannelType, IncomingComment, IncomingMessage, StoryReply
from app.errors import AppError
from app.lib.retry import with_retry
from app.lib.timefmt import iso_from_epoch_ms, now_iso
from app.logging_config import log_error, logger

_GRAPH_BASE = "https://graph.instagram.com/v21.0"


def _nn(a: Any, b: Any) -> Any:
    """JS `a ?? b` — fall back to `b` only when `a` is None (not when falsy)."""
    return a if a is not None else b


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _find_attachment_url(attachments: list[Any], attachment_type: str) -> str | None:
    for attachment in attachments:
        att = _as_dict(attachment)
        if att.get("type") == attachment_type:
            # `.payload?.url` — undefined when payload/url missing.
            return _as_dict(att.get("payload")).get("url")
    return None


class InstagramProvider:
    channel = ChannelType.INSTAGRAM

    def parse_webhook(self, payload: Any) -> list[IncomingMessage]:
        body = _as_dict(payload)
        body_object = body.get("object")
        if body_object != "instagram" and body_object != "page":
            return []

        out: list[IncomingMessage] = []
        for entry in _as_list(body.get("entry")):
            entry = _as_dict(entry)
            entry_page_id = entry.get("id")
            for message_event in _as_list(entry.get("messaging")):
                message_event = _as_dict(message_event)

                platform_raw = message_event.get("platform")
                platform = platform_raw.lower() if isinstance(platform_raw, str) else None
                recipient_id = _as_dict(message_event.get("recipient")).get("id")
                is_instagram_event = (
                    body_object == "instagram"
                    or platform == "instagram"
                    or (
                        body_object == "page"
                        and bool(entry_page_id and recipient_id and entry_page_id != recipient_id)
                    )
                )
                if not is_instagram_event:
                    continue

                external_id = _nn(recipient_id, entry_page_id)
                page_id = _nn(entry_page_id, recipient_id)
                sender = _as_dict(message_event.get("sender")).get("id")
                message = _as_dict(message_event.get("message"))
                text = message.get("text")
                attachments = _as_list(message.get("attachments"))
                audio_url = _find_attachment_url(attachments, "audio")
                image_url = _find_attachment_url(attachments, "image")
                reply_to_story = _as_dict(message.get("reply_to")).get("story")

                if sender == external_id or sender == page_id:
                    continue
                if not external_id or not page_id or not sender or not (text or audio_url or image_url):
                    continue

                timestamp_ms = message_event.get("timestamp")
                out.append(
                    IncomingMessage(
                        channel=ChannelType.INSTAGRAM,
                        external_user_id=sender,
                        external_message_id=message.get("mid"),
                        channel_identifier=external_id,
                        page_id=page_id,
                        text=_nn(text, ""),
                        audio_url=_nn(audio_url, None),
                        image_url=_nn(image_url, None),
                        story_reply=(
                            StoryReply(
                                story_id=_as_dict(reply_to_story).get("id"),
                                story_url=_as_dict(reply_to_story).get("url"),
                            )
                            if reply_to_story
                            else None
                        ),
                        timestamp=iso_from_epoch_ms(timestamp_ms) if timestamp_ms else now_iso(),
                        raw_payload=message_event,
                    )
                )
        return out

    def parse_comment_webhook(self, payload: Any) -> list[IncomingComment]:
        body = _as_dict(payload)
        if body.get("object") != "instagram":
            return []

        out: list[IncomingComment] = []
        for entry in _as_list(body.get("entry")):
            entry = _as_dict(entry)
            business_id = entry.get("id")
            if not business_id:
                continue
            for change in _as_list(entry.get("changes")):
                change = _as_dict(change)
                if change.get("field") != "comments":
                    continue
                value = _as_dict(change.get("value"))
                comment_id = value.get("id")
                from_obj = _as_dict(value.get("from"))
                from_user_id = from_obj.get("id")
                text = value.get("text") or ""
                if not comment_id or not from_user_id or not text.strip():
                    continue

                entry_time = entry.get("time")
                out.append(
                    IncomingComment(
                        channel=ChannelType.INSTAGRAM,
                        comment_id=comment_id,
                        channel_identifier=business_id,
                        media_id=_as_dict(value.get("media")).get("id"),
                        parent_comment_id=_nn(value.get("parent_id"), None),
                        from_user_id=from_user_id,
                        from_username=_nn(from_obj.get("username"), None),
                        text=text,
                        timestamp=(
                            iso_from_epoch_ms(entry_time * 1000) if entry_time else now_iso()
                        ),
                        raw_payload=change,
                    )
                )
        return out

    def reply_to_comment(self, *, access_token: str, comment_id: str, message: str) -> None:
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}

        def _call() -> None:
            response = httpx.post(
                f"{_GRAPH_BASE}/{comment_id}/replies",
                headers=headers,
                json={"message": message[:950]},
            )
            if not response.is_success:
                try:
                    err_body = response.json()
                except ValueError:
                    err_body = None
                logger.error("Instagram comment reply error", {"body": err_body})
                raise AppError(
                    f"Instagram comment reply failed: {response.status_code}",
                    502,
                    "INSTAGRAM_COMMENT_REPLY_FAILED",
                )

        with_retry(_call)

    def send_private_reply_to_comment(
        self, *, access_token: str, channel_identifier: str, comment_id: str, message: str
    ) -> None:
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}

        def _call() -> None:
            response = httpx.post(
                f"{_GRAPH_BASE}/{channel_identifier}/messages",
                headers=headers,
                json={
                    "recipient": {"comment_id": comment_id},
                    "message": {"text": message[:1999]},
                },
            )
            if not response.is_success:
                try:
                    err_body = response.json()
                except ValueError:
                    err_body = None
                logger.error("Instagram private reply error", {"body": err_body})
                raise AppError(
                    f"Instagram private reply failed: {response.status_code}",
                    502,
                    "INSTAGRAM_PRIVATE_REPLY_FAILED",
                )

        with_retry(_call)

    def send_message(
        self,
        *,
        access_token: str,
        channel_identifier: str,
        to: str,
        message: str,
        page_id: str | None = None,
        image_urls: list[str] | None = None,
    ) -> None:
        endpoint = f"{_GRAPH_BASE}/{channel_identifier}/messages"
        headers = {"Authorization": f"Bearer {access_token}", "Content-Type": "application/json"}

        def _send_image(url: str) -> None:
            response = httpx.post(
                endpoint,
                headers=headers,
                json={
                    "recipient": {"id": to},
                    "messaging_type": "RESPONSE",
                    "message": {"attachment": {"type": "image", "payload": {"url": url, "is_reusable": True}}},
                },
            )
            if not response.is_success:
                # FLAG (faithful to the source): unguarded `.json()` — a
                # non-JSON error body raises here instead of the intended
                # AppError below, masking it. Not fixed; see module docstring.
                err_body = response.json()
                logger.error("Instagram image send error", {"body": err_body})
                raise AppError(
                    f"Instagram image send failed: {response.status_code}", 502, "INSTAGRAM_SEND_FAILED"
                )

        def _send_text() -> None:
            response = httpx.post(
                endpoint,
                headers=headers,
                json={
                    "recipient": {"id": to},
                    "messaging_type": "RESPONSE",
                    "message": {"text": message[:1999]},
                },
            )
            if not response.is_success:
                err_body = response.json()  # FLAG: unguarded, see module docstring.
                logger.error("Instagram API error", {"body": err_body})
                raise AppError(
                    f"Instagram send failed: {response.status_code}", 502, "INSTAGRAM_SEND_FAILED"
                )

        try:
            if image_urls:
                # The caller (webhook-service) already applies the per-product
                # and overall image caps; this slice is just a hard backstop
                # so a bad caller can't fan out into an unbounded number of
                # send calls.
                for url in image_urls[:15]:
                    with_retry(lambda u=url: _send_image(u))
                    time.sleep(0.5)

            with_retry(_send_text)
        except Exception as error:  # noqa: BLE001 — mirror TS Sentry-capture + rethrow
            log_error("instagram_send_message_failed", {"client_id": "unknown"}, error)
            raise
