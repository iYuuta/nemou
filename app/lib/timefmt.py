"""JavaScript-compatible ISO timestamps.

The TS parser stamps timestamps with `new Date(...).toISOString()`, which is
always UTC with millisecond precision and a trailing `Z`
(e.g. `2024-06-01T12:00:00.000Z`). Python's `datetime.isoformat()` emits
microseconds and `+00:00`, so we format explicitly to keep byte-for-byte parity
with what the original stored.
"""

from __future__ import annotations

from datetime import datetime, timezone


def _to_iso_z(dt: datetime) -> str:
    dt = dt.astimezone(timezone.utc)
    millis = dt.microsecond // 1000
    return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{millis:03d}Z"


def iso_from_epoch_ms(ms: float) -> str:
    """`new Date(ms).toISOString()` — `ms` is epoch milliseconds."""
    return _to_iso_z(datetime.fromtimestamp(ms / 1000, tz=timezone.utc))


def now_iso() -> str:
    """`new Date().toISOString()`."""
    return _to_iso_z(datetime.now(timezone.utc))


def parse_iso(value: str) -> datetime:
    """Parse a Postgres/ISO-8601 timestamp into an aware UTC datetime.

    Mirrors `new Date(str)` for the timestamps we get back from PostgREST. Handles
    a trailing `Z`, an explicit offset, or a naive value (assumed UTC). Fractional
    seconds are re-padded to exactly 6 digits (microseconds) because Postgres
    trims trailing zeros (e.g. ".12") and `fromisoformat` on Python <3.11 only
    accepts 3- or 6-digit fractional seconds.
    """
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    # Normalize fractional seconds to exactly 6 digits (".12" -> ".120000",
    # ".123456789" -> ".123456"); zero-padding on the right preserves the value.
    if "." in text:
        head, _, tail = text.partition(".")
        digits = ""
        rest = ""
        for i, ch in enumerate(tail):
            if ch.isdigit():
                digits += ch
            else:
                rest = tail[i:]
                break
        text = f"{head}.{digits[:6].ljust(6, '0')}{rest}"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt
