"""The single entry point for owner notifications (replaces the old
hardcoded multi-provider fan-out, which pushed to every channel for every
client regardless of what that client actually wanted).

Two steps, both isolated:
  1. Always record the notification in the `notifications` table, so the
     dashboard keeps its history even when the outbound push never fires.
  2. Route the outbound push through `get_notifier(client)` — whichever
     channel that client's DB row names (Telegram today, WhatsApp later).

Isolation is the critical invariant carried over from the composite provider:
a notification failure must never propagate into the webhook pipeline, where
it would abort processing AFTER the customer was already told their order is
confirmed but BEFORE the conversation reset, causing a duplicate lead on the
next message. Failures are logged, never raised.
"""

from __future__ import annotations

from typing import Any, Callable

from app.domain.entities import Client
from app.logging_config import log_error
from app.providers.notifications.base import NotifierBase
from app.providers.notifications.factory import get_notifier


class OwnerNotificationService:
    def __init__(
        self,
        notification_repository: Any,
        notifier_factory: Callable[[Client], NotifierBase] = get_notifier,
    ) -> None:
        self._notification_repository = notification_repository
        self._notifier_factory = notifier_factory

    def notify_owner(
        self, *, client: Client, subject: str, body: str, lead_id: str | None = None
    ) -> None:
        try:
            self._notification_repository.create(
                client_id=client.id,
                lead_id=lead_id,
                type="DASHBOARD",
                subject=subject,
                body=body,
            )
        except Exception as error:  # noqa: BLE001
            # Losing the audit row must not cost the owner their actual alert,
            # so this failure doesn't skip the send below.
            log_error(
                "owner_notification_log_failed",
                {"client_id": client.id, "subject": subject},
                error,
            )

        notifier: NotifierBase | None = None
        try:
            notifier = self._notifier_factory(client)
            notifier.send(
                f"{subject}\n\n{body}", subject=subject, body=body, lead_id=lead_id
            )
        except Exception as error:  # noqa: BLE001
            log_error(
                "owner_notification_failed",
                {
                    "notifier": type(notifier).__name__ if notifier is not None else None,
                    "client_id": client.id,
                    "notifier_type": client.notifier_type,
                    "subject": subject,
                },
                error,
            )
