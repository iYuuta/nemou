"""Port of repositories/supabase/client-channel-repository.ts — resolution
slice only.

Bot-facing scope: only the two lookups `ChannelResolutionService` needs.
`create`/`update`/`delete`/`find_by_id`/`list_by_client_id(s)` belong to the
dashboard's channel-connect flow (they call `encrypt_secret`, which this repo
never needs) — out of bot-logic scope, deliberately not ported here.
"""

from __future__ import annotations

import re
from typing import Any

from app.domain.entities import ChannelType, ClientChannel
from app.lib.supabase_client import get_supabase
from app.repositories._supabase_util import enum_value, run_query
from app.repositories.mappers import map_client_channel_row

# Identifiers come from webhook payloads, not user input, but are still
# interpolated into a raw PostgREST `.or_()` filter string — restrict to a
# safe character set (Meta ids are numeric) rather than trusting them as-is.
_SAFE_IDENTIFIER = re.compile(r"^[A-Za-z0-9_-]+$")


class SupabaseClientChannelRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def find_by_type_and_external_id(
        self, channel_type: ChannelType, external_id: str
    ) -> ClientChannel | None:
        response = run_query(
            self._db.table("client_channels")
            .select("*")
            .eq("channel_type", enum_value(channel_type))
            .eq("external_id", external_id)
            .eq("status", "ACTIVE")
            .maybe_single(),
            message="Failed to resolve incoming channel",
            code="CHANNEL_RESOLVE_FAILED",
        )
        return map_client_channel_row(response.data) if response.data else None

    def find_by_type_and_any_identifier(
        self, channel_type: ChannelType, identifiers: list[str]
    ) -> ClientChannel | None:
        # TS: `[...new Set(identifiers)].filter(id => /^[A-Za-z0-9_-]+$/.test(id))`
        safe_identifiers = list(
            dict.fromkeys(i for i in identifiers if _SAFE_IDENTIFIER.match(i))
        )
        if not safe_identifiers:
            return None

        or_filter = ",".join(
            part
            for identifier in safe_identifiers
            for part in (f"external_id.eq.{identifier}", f"page_id.eq.{identifier}")
        )

        response = run_query(
            self._db.table("client_channels")
            .select("*")
            .eq("channel_type", enum_value(channel_type))
            .eq("status", "ACTIVE")
            .or_(or_filter)
            .maybe_single(),
            message="Failed to resolve incoming channel",
            code="CHANNEL_RESOLVE_FAILED",
        )
        return map_client_channel_row(response.data) if response.data else None
