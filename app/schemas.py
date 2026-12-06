"""Request validation — ported incrementally from modules/schemas.ts.

Only the webhook GET verification query is needed so far.
"""

from __future__ import annotations

from typing import Any

from app.errors import AppError


def validate_webhook_query(params: dict[str, Any]) -> dict[str, str]:
    """Port of `webhookQuerySchema`: hub.mode / hub.verify_token / hub.challenge
    must all be present strings. On failure the caller raises the 400 that the
    route's `safeParse(...).success` check produces.
    """
    required = ("hub.mode", "hub.verify_token", "hub.challenge")
    result: dict[str, str] = {}
    for key in required:
        value = params.get(key)
        if not isinstance(value, str):
            raise AppError("Invalid webhook query", 400, "VALIDATION_ERROR")
        result[key] = value
    return result
