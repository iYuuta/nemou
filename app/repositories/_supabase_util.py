"""Shared helpers for the supabase-py repositories.

`run_query` centralizes the supabase-js -> supabase-py error-model translation:
supabase-js returns `{ data, error }` (never throws for a query error), so the
TS pattern is `if (error) throw new AppError(...)`. supabase-py instead RAISES
on a query error, so the faithful translation is to run `.execute()`, catch, and
re-raise as the same typed AppError. An AppError already in flight is passed
through unchanged.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import ChannelType
from app.errors import AppError


def enum_value(value: Any) -> Any:
    """`ChannelType.INSTAGRAM` -> `"INSTAGRAM"` for DB payloads/filters."""
    return value.value if isinstance(value, ChannelType) else value


class _EmptyResponse:
    """postgrest-py's `maybe_single().execute()` returns `None` (not a response
    object) when zero rows match, unlike supabase-js's `maybeSingle()` which
    always returns `{ data: null, error: null }`. Every call site is written
    against the supabase-js shape (`response.data`), so normalize the `None`
    case here rather than at each of the ~6 call sites."""

    data = None
    count = None


def run_query(builder: Any, *, message: str, code: str) -> Any:
    """Execute a supabase-py query builder, converting any driver error into the
    `AppError(message, 500, code)` the TS would have thrown for `{ error }`."""
    try:
        result = builder.execute()
    except AppError:
        raise
    except Exception as error:  # noqa: BLE001 — mirror supabase-js `if (error) throw`
        raise AppError(message, 500, code) from error
    return result if result is not None else _EmptyResponse()


def error_code(error: Exception) -> str | None:
    """PostgREST/pg error code (e.g. "23505"), duck-typed so it works for both
    the real `postgrest.APIError` and the test doubles."""
    return getattr(error, "code", None)
