"""Telegram owner notifications via the Bot API `sendMessage` method.

One bot token is shared by the whole platform (app-level `Settings`); each
client points that bot at its own chat through the `chat_id` in
`clients.notifier_config`. The owner adds the bot to their group/DM once and
the chat id goes in their DB row — no per-client bot registration.
"""

from __future__ import annotations

from typing import Any

import httpx

from app.config import Settings, get_settings
from app.errors import AppError
from app.lib.retry import with_retry
from app.providers.notifications.base import NotifierBase

_SEND_MESSAGE_URL = "https://api.telegram.org/bot{token}/sendMessage"


class TelegramNotifier(NotifierBase):
    def __init__(self, *, chat_id: str | None, settings: Settings | None = None) -> None:
        self._chat_id = chat_id
        self._settings = settings

    @property
    def _cfg(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    def send(self, message: str, **kwargs: Any) -> None:
        token = (self._cfg.telegram_bot_token or "").strip()
        chat_id = (self._chat_id or "").strip()
        # A TelegramNotifier only exists because this client's `notifier_type`
        # says TELEGRAM — it has explicitly opted in. So a missing token or chat
        # id here is a MISCONFIGURATION, not "unconfigured", and must be loud:
        # silently no-oping means the owner never learns they stopped receiving
        # lead alerts. `OwnerNotificationService` catches and log_errors this, so
        # it is loud in the logs while still unable to reach the webhook pipeline.
        # (A client that wants no notifications leaves `notifier_type` unset and
        # gets a NullNotifier instead — that path stays silent, as it should.)
        if not token:
            raise AppError(
                "TELEGRAM_BOT_TOKEN is not set, but this client's notifier_type is "
                "TELEGRAM — owner notifications cannot be delivered.",
                500,
                "TELEGRAM_TOKEN_MISSING",
            )
        if not chat_id:
            raise AppError(
                "notifier_config.chat_id is missing for this client, but its "
                "notifier_type is TELEGRAM — owner notifications cannot be delivered.",
                500,
                "TELEGRAM_CHAT_ID_MISSING",
            )

        def _call() -> None:
            response = httpx.post(
                _SEND_MESSAGE_URL.format(token=token),
                json={
                    "chat_id": chat_id,
                    "text": message,
                    "disable_web_page_preview": True,
                },
            )
            if not response.is_success:
                raise AppError(
                    "Telegram notification failed", 502, "TELEGRAM_NOTIFY_FAILED"
                )

        with_retry(_call)
