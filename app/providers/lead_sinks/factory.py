"""`get_lead_sink(client)` — resolves a client's external lead destination.

Mirrors `get_notifier`: reads `clients.lead_sink_type` and builds the matching
`LeadSinkBase` from that client's `clients.lead_sink_config`.

No call site uses this yet (leads go to the `leads` table as before). It's
ready for the first client that needs their leads mirrored somewhere — flip
their `lead_sink_type` and call `get_lead_sink(client).push_lead(...)`.
Adding `ShopifyLeadSink` later means one `_REGISTRY` entry and nothing else.
"""

from __future__ import annotations

from typing import Any, Callable

from app.domain.entities import Client
from app.logging_config import log_error
from app.providers.lead_sinks.base import LeadSinkBase, NullLeadSink
from app.providers.lead_sinks.google_sheets_lead_sink import GoogleSheetsLeadSink


def _config_str(config: dict[str, Any], key: str) -> str | None:
    value = config.get(key)
    return value.strip() or None if isinstance(value, str) else None


def _config_columns(config: dict[str, Any]) -> list[str] | None:
    value = config.get("columns")
    if isinstance(value, list):
        columns = [c for c in value if isinstance(c, str) and c.strip()]
        return columns or None
    return None


def _build_google_sheets(config: dict[str, Any]) -> LeadSinkBase:
    return GoogleSheetsLeadSink(
        spreadsheet_id=_config_str(config, "spreadsheet_id"),
        sheet_name=_config_str(config, "sheet_name") or "Leads",
        columns=_config_columns(config),
    )


# type -> builder, taking the client's `lead_sink_config`. Shared credentials
# come from Settings inside each sink, never from this dict.
_REGISTRY: dict[str, Callable[[dict[str, Any]], LeadSinkBase]] = {
    "GOOGLE_SHEETS": _build_google_sheets,
}


def get_lead_sink(client: Client) -> LeadSinkBase:
    """Never raises and never returns None — an unset or unrecognized
    `lead_sink_type` yields a `NullLeadSink`."""
    lead_sink_type = (client.lead_sink_type or "").strip().upper()
    if not lead_sink_type or lead_sink_type == "NONE":
        return NullLeadSink()

    build = _REGISTRY.get(lead_sink_type)
    if build is None:
        log_error(
            "unknown_lead_sink_type",
            {"client_id": client.id, "lead_sink_type": lead_sink_type},
            ValueError(f"No lead sink registered for type {lead_sink_type!r}"),
        )
        return NullLeadSink()

    return build(client.lead_sink_config or {})
