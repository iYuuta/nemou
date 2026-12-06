"""Port of repositories/supabase/agent-repository.ts — the whole TS file
(it only ever had this one method)."""

from __future__ import annotations

from typing import Any

from app.domain.entities import Agent
from app.lib.supabase_client import get_supabase
from app.repositories._supabase_util import run_query
from app.repositories.mappers import map_agent_row


class SupabaseAgentRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def find_active_by_client_id(self, client_id: str) -> Agent | None:
        response = run_query(
            self._db.table("agents")
            .select("*")
            .eq("client_id", client_id)
            .eq("enabled", True)
            .order("created_at", desc=True)
            .limit(1)
            .maybe_single(),
            message="Failed to load agent",
            code="AGENT_LOAD_FAILED",
        )
        return map_agent_row(response.data) if response.data else None
