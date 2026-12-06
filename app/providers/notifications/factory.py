"""`get_notifier(client)` — resolves a client's owner-notification channel.

Reads `clients.notifier_type` and builds the matching `NotifierBase` from that
client's `clients.notifier_config`. Calling code never names a concrete
channel, so switching a client from Telegram to WhatsApp is a DB row change.

Adding a channel later (`WhatsAppNotifier`) means one `_REGISTRY` entry here
and nothing else — no call site changes.
"""

from __future__ import annotations

from typing import Any, Callable

from app.domain.entities import Client
from app.logging_config import log_error
from app.providers.notifications.base import NotifierBase, NullNotifier
from app.providers.notifications.telegram_notifier import TelegramNotifier


def _config_str(config: dict[str, Any], key: str) -> str | None:
    """Per-client config values arrive from JSONB, so tolerate non-strings
    (a chat id typed as a number in the dashboard is common) and blanks."""
    value = config.get(key)
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


# type -> builder. The builder takes the client's `notifier_config` dict and
# returns a ready-to-use notifier; shared secrets come from Settings inside
# each notifier, never from this dict.
_REGISTRY: dict[str, Callable[[dict[str, Any]], NotifierBase]] = {
    "TELEGRAM": lambda config: TelegramNotifier(chat_id=_config_str(config, "chat_id")),
}


def get_notifier(client: Client) -> NotifierBase:
    """Never raises and never returns None — an unset or unrecognized
    `notifier_type` yields a `NullNotifier`, so callers stay branch-free."""
    notifier_type = (client.notifier_type or "").strip().upper()
    if not notifier_type or notifier_type == "NONE":
        return NullNotifier()

    build = _REGISTRY.get(notifier_type)
    if build is None:
        # A typo'd/retired type in the DB must not break notifications for
        # that client's whole pipeline — log it and fall back to no-op.
        log_error(
            "unknown_notifier_type",
            {"client_id": client.id, "notifier_type": notifier_type},
            ValueError(f"No notifier registered for type {notifier_type!r}"),
        )
        return NullNotifier()

    return build(client.notifier_config or {})
