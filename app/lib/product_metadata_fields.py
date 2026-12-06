"""Port of the `coerceAttributeFilterValues` slice of lib/product-metadata-fields.ts.

Only the function the webhook tool loop uses (attribute-filter coercion for
`search_products`) is ported; the rest of that module is dashboard/schema
concern. Faithful port of the value coercion, including the JS `Number(...)`
integer-vs-float behavior (an integer-valued literal becomes an int, matching
`JSON.stringify` output and the JSONB `@>` containment the filter feeds).
"""

from __future__ import annotations

import re
from typing import Any

_NUMERIC_PATTERN = re.compile(r"^-?\d+(\.\d+)?$")
_MAX_ATTRIBUTE_KEYS = 10


def coerce_attribute_filter_values(raw: Any) -> dict[str, Any] | None:
    # TS: `!raw || typeof raw !== "object" || Array.isArray(raw)` -> null. A dict
    # is the only accepted shape; None/list/scalar -> None.
    if not raw or not isinstance(raw, dict):
        return None

    entries = list(raw.items())[:_MAX_ATTRIBUTE_KEYS]
    result: dict[str, Any] = {}

    for key, value in entries:
        # number OR boolean kept as-is (bool checked implicitly — a bool is a
        # valid JS number|boolean value; only non-string non-number is skipped).
        if isinstance(value, bool) or isinstance(value, (int, float)):
            result[key] = value
            continue
        if not isinstance(value, str):
            continue
        trimmed = value.strip()
        if len(trimmed) == 0:
            continue
        if _NUMERIC_PATTERN.match(trimmed):
            # JS Number(): integer literal -> int, decimal -> float.
            result[key] = int(trimmed) if "." not in trimmed else float(trimmed)
        elif trimmed.lower() == "true" or trimmed.lower() == "false":
            result[key] = trimmed.lower() == "true"
        else:
            result[key] = trimmed

    return result if len(result) > 0 else None
