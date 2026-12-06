"""Port of lib/vector.ts — pgvector interop helpers.

PostgREST has no native vector encoder, so a `vector` column/argument is passed
as its text literal form — `[a,b,c]` — which pgvector's input function parses on
the DB side. The bot's product-search path only uses `format_vector` (the RPC
argument); `to_vector_literal` is the INSERT/UPDATE variant used by product
indexing (dashboard), ported here for completeness alongside its sibling.
"""

from __future__ import annotations


def format_vector(values: list[float]) -> str:
    return "[" + ",".join(_num(v) for v in values) + "]"


def to_vector_literal(values: list[float] | None) -> str | None:
    """INSERT/UPDATE variant: passes null through so a product with no embedding
    stores SQL NULL rather than an empty vector literal."""
    return format_vector(values) if values else None


def _num(value: float) -> str:
    # JS `Array.prototype.join` stringifies numbers without a trailing ".0"
    # (1.0 -> "1"); Python's str(1.0) is "1.0". Match JS: emit ints without a
    # decimal point, floats via repr (shortest round-trippable form).
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return repr(value)
