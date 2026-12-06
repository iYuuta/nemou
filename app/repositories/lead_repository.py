"""Port of repositories/supabase/lead-repository.ts — bot-facing slice only.

Only `create_lead` (`lead_type` hardcoded to "LEAD", matching the source —
"BOOKING" leads are created elsewhere, not by the webhook). The rest
(`find_by_id`/`update_status`/`list_by_client`, used by the dashboard's leads
UI) is deliberately not ported here — out of bot-logic scope.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import Lead
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.logging_config import log_error
from app.repositories.mappers import map_lead_row


class SupabaseLeadRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def create_lead(self, *, client_id: str, conversation_id: str, data: dict[str, Any]) -> Lead:
        try:
            response = (
                self._db.table("leads")
                .insert(
                    {
                        "client_id": client_id,
                        "conversation_id": conversation_id,
                        "lead_type": "LEAD",
                        "lead_data": data,
                    }
                )
                .execute()
            )
            row = response.data[0] if response.data else None
            if not row:
                raise AppError("Failed to create lead", 500, "LEAD_CREATE_FAILED")
            return map_lead_row(row)
        except Exception as error:  # noqa: BLE001 — mirror TS outer Sentry+rethrow
            log_error("lead_create_failed", {"client_id": client_id}, error)
            if isinstance(error, AppError):
                raise
            raise AppError("Failed to create lead", 500, "LEAD_CREATE_FAILED") from error
