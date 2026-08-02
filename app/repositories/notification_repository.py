"""Port of repositories/supabase/notification-repository.ts.

Whole TS file (it only ever had this one method) — used by
`OwnerNotificationService` to log every owner notification, even the ones the
bot only ever fires and forgets.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import Notification
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.repositories.mappers import map_notification_row


class SupabaseNotificationRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def create(
        self, *, client_id: str, lead_id: str | None, type: str, subject: str, body: str
    ) -> Notification:
        try:
            response = (
                self._db.table("notifications")
                .insert(
                    {
                        "client_id": client_id,
                        "lead_id": lead_id,
                        "type": type,
                        "subject": subject,
                        "body": body,
                    }
                )
                .execute()
            )
            row = response.data[0] if response.data else None
        except Exception as error:  # noqa: BLE001
            raise AppError(
                "Failed to create notification", 500, "NOTIFICATION_CREATE_FAILED"
            ) from error
        if not row:
            raise AppError("Failed to create notification", 500, "NOTIFICATION_CREATE_FAILED")
        return map_notification_row(row)
