"""Minimal structured logger.

Port note: the TS `lib/logger.ts` mirrors every line to dated files under
`logs/`; only the general mirroring is skipped here (an infra concern, not bot
behavior). The dedicated `tokenUsage` channel IS ported — see
`log_token_usage` below — since terminal output scrolls away and per-call
token counts are needed later to reconstruct cost.
"""

from __future__ import annotations

import json
import logging
import sys
from pathlib import Path
from typing import Any

_handler = logging.StreamHandler(sys.stdout)
_handler.setFormatter(logging.Formatter("%(message)s"))

_base = logging.getLogger("nemou")
if not _base.handlers:
    _base.addHandler(_handler)
    _base.setLevel(logging.INFO)
    _base.propagate = False


def _payload(message: str, data: dict[str, Any] | None) -> str:
    payload: dict[str, Any] = {"message": message}
    if data:
        payload.update(data)
    return json.dumps(payload, default=str)


def _emit(level: int, message: str, data: dict[str, Any] | None) -> None:
    _base.log(level, _payload(message, data))


# Per-call token counts (input/output), persisted to a file — terminal output
# scrolls away and gets lost, and this is what you need later to reconstruct
# cost per message. Mirrors the TS source's dedicated tokenUsage file channel.
_TOKEN_USAGE_LOG_PATH = Path(__file__).resolve().parent.parent / "logs" / "token_usage.log"
_TOKEN_USAGE_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

_token_usage_handler = logging.FileHandler(_TOKEN_USAGE_LOG_PATH)
_token_usage_handler.setFormatter(logging.Formatter("%(message)s"))

_token_usage_file_logger = logging.getLogger("nemou.token_usage")
if not _token_usage_file_logger.handlers:
    _token_usage_file_logger.addHandler(_token_usage_handler)
    _token_usage_file_logger.setLevel(logging.INFO)
    _token_usage_file_logger.propagate = False


def log_token_usage(data: dict[str, Any]) -> None:
    """`data` carries callType/clientId/model plus promptTokens (input),
    candidatesTokens + thoughtsTokens (output), and totalTokens. Logged to the
    console like any other event AND appended to logs/token_usage.log."""
    _emit(logging.INFO, "token_usage", data)
    _token_usage_file_logger.info(_payload("token_usage", data))


class _Logger:
    def info(self, message: str, data: dict[str, Any] | None = None) -> None:
        _emit(logging.INFO, message, data)

    def warning(self, message: str, data: dict[str, Any] | None = None) -> None:
        _emit(logging.WARNING, message, data)

    def error(self, message: str, data: dict[str, Any] | None = None) -> None:
        _emit(logging.ERROR, message, data)


logger = _Logger()


def log_error(event: str, context: dict[str, Any], error: object) -> None:
    """Port of `logError(event, context, error)`.

    Repositories wrap driver errors as `AppError(message, ...) from error`
    (see `_supabase_util.run_query`) to give a stable, user-safe message — but
    that means the original driver/Postgres error (the actually diagnostic
    part) is normally invisible in logs. Surface it via `__cause__` if present.
    """
    detail = str(error)
    cause = getattr(error, "__cause__", None)
    if cause is not None:
        detail = f"{detail} (caused by {cause!r})"
    logger.error(event, {**context, "error": detail})
