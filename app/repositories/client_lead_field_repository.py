"""Port of repositories/supabase/client-lead-field-repository.ts — bot-facing
slice only.

Only `list_by_client_id` (what the FSM/prompt/tool-schema builders need). The
full CRUD (`create`/`find_by_id`/`update`/`delete`, used by the dashboard's
lead-field configuration UI) is deliberately not ported here — out of
bot-logic scope.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import ClientLeadField
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.repositories._supabase_util import run_query
from app.repositories.mappers import map_client_lead_field_row


class SupabaseClientLeadFieldRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def list_by_client_id(self, client_id: str) -> list[ClientLeadField]:
        response = run_query(
            self._db.table("client_lead_fields")
            .select("*")
            .eq("client_id", client_id)
            .order("sort_order", desc=False)
            .order("created_at", desc=False),
            message="Failed to list client lead fields",
            code="CLIENT_LEAD_FIELD_LIST_FAILED",
        )
        # TS: `if (error || !data) throw` — an empty (but non-null) result is
        # NOT an error there (`[]` is truthy), only a missing `data` is.
        if response.data is None:
            raise AppError(
                "Failed to list client lead fields", 500, "CLIENT_LEAD_FIELD_LIST_FAILED"
            )
        return [map_client_lead_field_row(row) for row in response.data]
