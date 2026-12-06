"""Port of repositories/supabase/client-repository.ts — bot-facing slice only.

Only `find_by_id` (the tenant lookup the webhook does before any expensive
work). The full CRUD (`create`/`list`/`update`/`delete`/`find_by_owner_id`,
used by the dashboard's client-management API) is deliberately not ported
here — out of bot-logic scope.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import Client
from app.lib.supabase_client import get_supabase
from app.repositories._supabase_util import run_query
from app.repositories.mappers import map_client_row


class SupabaseClientRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def find_by_id(self, client_id: str) -> Client | None:
        response = run_query(
            self._db.table("clients").select("*").eq("id", client_id).maybe_single(),
            message="Failed to read client",
            code="CLIENT_READ_FAILED",
        )
        return map_client_row(response.data) if response.data else None
