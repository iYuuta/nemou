"""Human-readable owner-notification text for a captured lead.

NEW (not in the ported TS source). The source dumped the raw lead dict into the
notification with `JSON.stringify(data, null, 2)`, so the owner received braces,
quotes and camelCase keys in their Telegram message. This renders the same data
as plain labelled lines instead.

Everything here is driven by the CLIENT'S OWN configured lead fields
(`client_lead_fields`), never by a hardcoded field list — each business type's
template provisions a different set (see `business_templates.py`), so a clothing
shop gets `Product requested` while a hotel gets `Check-in` / `Check-out` and a
clinic gets an appointment date. Labels and ordering come from the DB rows
(`label`, `sort_order`), which is what the dashboard lets the owner edit, so
renaming a field there changes the notification with no code change.

The headline noun is likewise per business type: a restaurant owner should read
"New reservation request", not "New lead". Nothing here ever says a booking is
confirmed — every template explicitly tells the bot it may not confirm one, so
these are always *requests* awaiting the owner.
"""

from __future__ import annotations

import math
import re
from typing import Any

from app.domain.entities import BusinessType

# Business types whose capture is a date-bound reservation rather than a sales
# lead — their templates provision pickup/return dates and tell the bot a human
# must confirm.
_RESERVATION_TYPES = frozenset(
    {
        BusinessType.RESTAURANT,
        BusinessType.CAFE,
        BusinessType.HOTEL,
        BusinessType.CAR_RENTAL,
        BusinessType.TRAVEL_AGENCY,
    }
)

# Business types whose capture is a personal appointment slot.
_APPOINTMENT_TYPES = frozenset(
    {
        BusinessType.DENTAL_CLINIC,
        BusinessType.MEDICAL_CLINIC,
        BusinessType.SALON,
        BusinessType.SPA,
        BusinessType.AUTO_REPAIR,
        BusinessType.HOME_SERVICES,
        BusinessType.LAW_FIRM,
        BusinessType.APPOINTMENT_BASED,
    }
)

_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def lead_event_headline(business_type: Any, *, escalated: bool) -> str:
    """The notification's first line / subject prefix.

    An explicit human-handoff request outranks the business type — the owner
    needs to know a person asked for a human, whatever the vertical."""
    if escalated:
        return "Human handoff requested"

    try:
        resolved = (
            business_type
            if isinstance(business_type, BusinessType)
            else BusinessType(str(business_type))
        )
    except ValueError:
        # Unknown/legacy business_type in the DB must not break a notification.
        return "New lead"

    if resolved in _RESERVATION_TYPES:
        return "New reservation request"
    if resolved in _APPOINTMENT_TYPES:
        return "New appointment request"
    return "New lead"


def _humanize_key(field_key: str) -> str:
    """Fallback label for a value with no matching configured field: turn
    `productRequested` / `product_requested` into `Product requested`."""
    spaced = _CAMEL_BOUNDARY.sub(" ", field_key.replace("_", " ")).strip()
    if not spaced:
        return field_key
    return spaced[0].upper() + spaced[1:].lower()


def _display_value(value: Any) -> str | None:
    """Render one stored value for a human. Returns None for anything that
    should be omitted (blank/absent), so empty optional fields don't clutter
    the message with `Notes: `."""
    if value is None:
        return None
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, (int, float)):
        if isinstance(value, float):
            if not math.isfinite(value):
                return None
            if value.is_integer():
                return str(int(value))
        return str(value)
    if isinstance(value, (list, tuple)):
        parts = [p for p in (_display_value(v) for v in value) if p]
        return ", ".join(parts) or None
    if isinstance(value, dict):
        parts = [f"{_humanize_key(k)}: {v}" for k, v in ((k, _display_value(v)) for k, v in value.items()) if v]
        return "; ".join(parts) or None
    text = str(value).strip()
    return text or None


def format_lead_notification_body(
    lead_data: dict[str, Any], client_lead_fields: list[Any]
) -> str:
    """`Label: value` lines, ordered by the client's own `sort_order`.

    Any value whose key has no configured field is still shown (with a
    humanized key) rather than dropped — losing captured customer data from the
    owner's alert is worse than an imperfect label."""
    lines: list[str] = []
    seen: set[str] = set()

    for field_def in sorted(client_lead_fields, key=lambda f: getattr(f, "sort_order", 0)):
        key = getattr(field_def, "field_key", None)
        if not key or key in seen:
            continue
        seen.add(key)
        rendered = _display_value(lead_data.get(key))
        if rendered is not None:
            label = getattr(field_def, "label", None) or _humanize_key(key)
            lines.append(f"{label}: {rendered}")

    for key, value in lead_data.items():
        if key in seen:
            continue
        rendered = _display_value(value)
        if rendered is not None:
            lines.append(f"{_humanize_key(key)}: {rendered}")

    if not lines:
        # The FSM only hands off once the required fields are filled, so this is
        # a should-not-happen — but an alert saying "something came in, go look"
        # still beats an empty message body.
        return "A lead was captured but no field values were recorded."

    return "\n".join(lines)


def format_lead_notification(
    *,
    business_name: str,
    business_type: Any,
    lead_data: dict[str, Any],
    client_lead_fields: list[Any],
    escalated: bool,
) -> tuple[str, str]:
    """Returns `(subject, body)` for `NotificationProvider.notify_owner`.

    The Telegram message is rendered as `f"{subject}\\n\\n{body}"` by
    `OwnerNotificationService`, so this reads end-to-end as:

        New lead: Atlas

        Full name: Sara
        Phone number: 0600000000
        Product requested: Hoodie oversize noir
    """
    headline = lead_event_headline(business_type, escalated=escalated)
    body = format_lead_notification_body(lead_data, client_lead_fields)
    if escalated:
        body = "The customer asked to speak to a human.\n\n" + body
    return f"{headline}: {business_name}", body
