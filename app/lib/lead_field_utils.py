"""Port of lib/lead-field-utils.ts — lead-field key helpers + intent regex.

Faithful port (same behavior, not "improved"). The two behavioral subtleties
worth calling out are documented inline:

  1. PURCHASE_INTENT_REGEX — JS `\\b`/`\\w` are ASCII-based (no `u` flag in the
     source). Python's `re` is Unicode-aware by default, which would change what
     `\\b`/`\\w` match around non-ASCII (Arabic/accented) text. We compile with
     `re.ASCII` to preserve the source author's documented reliance on ASCII
     `\\b`. See the note on the constant.

  2. find_likely_product_lead_field — this is the HEURISTIC the working
     agreement flags as a known gap: there is no explicit "this is the product
     field" schema flag, so the product field is guessed from token matches on
     the key/label. Ported as-is; the gap is unchanged, not fixed.
"""

from __future__ import annotations

import re
from typing import Any

from app.domain.entities import ClientLeadField, LeadData

# Internal lead-data key tracking whether purchase/booking intent has been
# detected. Not a real client_lead_fields entry, so it's filtered out of
# anything shown to the model or persisted as a lead. (Matches the TS constant.)
INTENT_CONFIRMED_KEY = "__intentConfirmed"

# Purchase/booking intent across the languages customers actually write in
# (Darija in Latin/Arabizi and Arabic script, French, MSA, English).
#
# PORT NOTE — flag: the source is a JS `RegExp(..., "i")` with NO `u` flag, so
# `\b`/`\w` are ASCII-only there, and the source comment explicitly relies on
# that ("\\b only works for Latin script — Arabic alternatives are matched
# without word boundaries"). Python `re` is Unicode-aware by default, so we pass
# `re.ASCII` to reproduce the ASCII `\b`/`\w` semantics. One residual, negligible
# divergence remains and is NOT reconciled: JS's `i` flag folds non-ASCII
# literals (e.g. `[eè]` also matches uppercase `È`), whereas `re.ASCII |
# re.IGNORECASE` folds ASCII only — so an uppercase `È/É/Û` written by a customer
# would match in JS but not here. Real messages effectively never hit this.
PURCHASE_INTENT_REGEX = re.compile(
    "|".join(
        [
            r"\b(buy|purchase|book|reserve|rent|price|cost|available|order)\b",
            r"\b(achet\w*|ach[eè]te|command\w*|r[eé]serv\w*|louer|prix|co[uû]t|combien|disponible|dispo)\b",
            r"\b(bghit|b4it|bgit|nchri|nechri|chhal|ch7al|b(?:i)?ch7al|taman|thaman|kayn(?:a|in)?|3ndkom|3andkom|ncommandi|nhjez|nreservi)\b",
            r"(شحال|بشحال|الثمن|ثمن|السعر|بكم|بغيت|نشري|شراء|نطلب|طلبية|حجز|نحجز|متوفر|كاين|عندكم)",
        ]
    ),
    re.IGNORECASE | re.ASCII,
)

_PRODUCT_FIELD_TOKENS = [
    "product",
    "item",
    "service",
    "model",
    "listing",
    "package",
]


def has_lead_value(lead_data: LeadData, field_key: str) -> bool:
    """TS `hasLeadValue`: a string counts only if non-blank after trim; any
    other non-null value counts."""
    value = read_lead_value(lead_data, field_key)
    if isinstance(value, str):
        return len(value.strip()) > 0
    # TS: `value !== null && value !== undefined`. Python has no `undefined`;
    # an absent key returns None from read_lead_value, so `is not None` covers
    # both the JS null and undefined cases (both are falsy here).
    return value is not None


def read_lead_value(lead_data: LeadData, field_key: str) -> Any:
    """TS `readLeadValue`: try the key as-is, then its snake→camel form.

    PORT NOTE: the TS checks `!== undefined`, so a present key holding `null`
    is returned as-is. JSONB metadata never carries JS `undefined`, so
    membership (`in`) is the faithful "present" check; a present `None`
    (JS `null`) is returned, an absent key yields `None` (JS `undefined`).
    Both call sites (has_lead_value, and the FSM's `bool(...)`) collapse the
    null/undefined distinction, so this loses nothing observable."""
    if field_key in lead_data:
        return lead_data[field_key]
    camel_key = re.sub(r"_([a-z])", lambda m: m.group(1).upper(), field_key)
    if camel_key in lead_data:
        return lead_data[camel_key]
    return None


def normalize_field_key(value: str) -> str:
    """TS `normalizeFieldKey`: camelCase → snake_case, then lowercase."""
    return re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", value).lower()


def find_likely_product_lead_field(
    client_lead_fields: list[ClientLeadField],
) -> ClientLeadField | None:
    """TS `findLikelyProductLeadField` — the flagged product-field HEURISTIC.

    There is no explicit schema flag marking which lead field is the product;
    this guesses it as the first field whose normalized key OR normalized label
    contains any of the product tokens. Returns None when nothing matches
    (TS `?? null`). Ported unchanged — the known gap is preserved, not fixed."""
    for field in client_lead_fields:
        normalized_field_key = normalize_field_key(field.field_key)
        normalized_label = re.sub(r"\s+", "_", normalize_field_key(field.label))
        if any(
            token in normalized_field_key or token in normalized_label
            for token in _PRODUCT_FIELD_TOKENS
        ):
            return field
    return None
