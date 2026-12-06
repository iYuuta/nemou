"""FastAPI entrypoint + the /api/webhook route.

Port of app/api/webhook/route.ts, with ONE deliberate divergence: GET (Meta
verification handshake) is ported in full, unchanged. POST verifies the
signature, parses the JSON body, and rate-limits exactly like the source —
but then, instead of `await webhookService.process(payload)` (the TS runs the
whole pipeline synchronously inside the request, hence its `maxDuration = 60`
comment), it hands the payload to the async debounce buffer
(`app/services/webhook_buffer.py`) as a background task and acks immediately.

That divergence was a deliberate, explicit decision (not a fidelity gap): the
debounce/merge buffer is NEW behavior with no TS equivalent, and it
intentionally waits out a rolling multi-second window before replying — which
does not fit inside a single request/response cycle the way Meta expects a
fast ack. See `webhook_buffer.py`'s module docstring for the full reasoning.

`withErrorBoundary` + `toHttpError` are reproduced via exception handlers: an
AppError becomes `{error, code}` with its status; anything else becomes a
generic 500 `{error:"Internal server error", code:"INTERNAL_ERROR"}` (this is
also what a JSON.parse failure maps to, matching the TS).
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from app.config import get_settings
from app.container import create_webhook_buffer
from app.errors import AppError, to_http_error
from app.lib.rate_limit import enforce_rate_limit
from app.lib.webhook_signature import verify_meta_signature
from app.logging_config import logger
from app.providers.channels.instagram import InstagramProvider
from app.schemas import validate_webhook_query

app = FastAPI(title="nemou-ig-bot")

# Only Instagram is wired, matching the TS container's `channelProviders`.
_channel_providers = [InstagramProvider()]

# Module-level singleton: the debounce buffer holds in-memory per-customer
# state across requests (see webhook_buffer.py), so it must NOT be rebuilt
# per-request — that would silently defeat the rolling window.
_webhook_buffer = create_webhook_buffer()


@app.exception_handler(AppError)
async def _app_error_handler(_request: Request, error: AppError) -> JSONResponse:
    status_code, body = to_http_error(error)
    return JSONResponse(status_code=status_code, content=body)


@app.exception_handler(Exception)
async def _unhandled_error_handler(_request: Request, error: Exception) -> JSONResponse:
    logger.error("Unhandled route error", {"error": str(error)})
    status_code, body = to_http_error(error)
    return JSONResponse(status_code=status_code, content=body)


def _nn(a: Any, b: Any) -> Any:
    return a if a is not None else b


def rate_limit_key(payload: Any) -> str:
    """Port of the route's `rateLimitKey`.

    Keyed off the connected page id and the sending customer (or, for comment
    webhooks, the actor under `changes[].value.from`) — both drawn from the
    already-signature-verified payload, so they can't be spoofed via headers.
    """
    body = payload if isinstance(payload, dict) else {}
    entries = body.get("entry")
    entry = entries[0] if isinstance(entries, list) and entries else {}
    entry = entry if isinstance(entry, dict) else {}

    page_id = _nn(entry.get("id"), "unknown")

    messaging = entry.get("messaging")
    sender_id: Any = None
    if isinstance(messaging, list) and messaging and isinstance(messaging[0], dict):
        sender_id = (messaging[0].get("sender") or {}).get("id")
    if sender_id is None:
        changes = entry.get("changes")
        if isinstance(changes, list) and changes and isinstance(changes[0], dict):
            value = changes[0].get("value") or {}
            sender_id = (value.get("from") or {}).get("id")
    sender_id = _nn(sender_id, "unknown")

    return f"webhook:{page_id}:{sender_id}"


@app.get("/api/webhook")
async def verify_webhook(request: Request) -> PlainTextResponse:
    settings = get_settings()
    parsed = validate_webhook_query(dict(request.query_params))
    if (
        parsed["hub.mode"] != "subscribe"
        or parsed["hub.verify_token"] != settings.webhook_verify_token
    ):
        raise AppError("Webhook verification failed", 403, "WEBHOOK_FORBIDDEN")
    return PlainTextResponse(parsed["hub.challenge"], status_code=200)


@app.post("/api/webhook")
async def receive_webhook(request: Request) -> JSONResponse:
    settings = get_settings()
    raw_body = await request.body()
    verify_meta_signature(
        payload=raw_body,
        signature_header=request.headers.get("x-hub-signature-256"),
        app_secret=settings.meta_app_secret,
    )
    payload = json.loads(raw_body)
    await enforce_rate_limit(rate_limit_key(payload))

    # Fire-and-forget: the buffer's own flush (after its debounce window, or
    # immediately for comments) is what actually calls into WebhookService —
    # see webhook_buffer.py. Not awaited, so a slow/long-running turn can't
    # hold this request open or trip Meta's delivery timeout.
    asyncio.create_task(_webhook_buffer.handle_payload(payload, _channel_providers))
    return JSONResponse(status_code=200, content={"ok": True})
