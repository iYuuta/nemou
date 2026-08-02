"""External lead-destination abstraction.

NOT the active lead path. Leads are persisted to the `leads` table by
`SupabaseLeadRepository` exactly as before; a lead sink is an *additional*
downstream destination (a client's Google Sheet, their Shopify store, ...)
that can be switched on per client later without touching the webhook.

Resolved per client by `get_lead_sink(client)` from the `lead_sink_type` /
`lead_sink_config` DB columns. Shared credentials (the Google service
account) come from app-level `Settings`; the client row carries only routing
params (spreadsheet id, sheet name).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any


class LeadSinkBase(ABC):
    @abstractmethod
    def push_lead(self, lead_data: dict[str, Any]) -> None:
        """Push one qualified lead to this client's external destination.

        Implementations no-op when their own config is incomplete and raise
        only on genuine delivery failure — matching `NotifierBase`, so a
        caller can isolate both the same way.
        """


class NullLeadSink(LeadSinkBase):
    """No-op sink for clients with no `lead_sink_type` set (the default for
    every client today). Keeps `get_lead_sink(client)` non-null so callers
    stay branch-free."""

    def push_lead(self, lead_data: dict[str, Any]) -> None:
        return None
