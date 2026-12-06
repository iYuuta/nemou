"""Port of lib/rate-limit.ts — DB-backed fixed-window limiter.

Backed by the `rate_limit_hit` Postgres function (see schema.sql), not an
in-process counter, so the limit holds across workers/instances. Fails OPEN on
any backend error: a rate-limit hiccup must not take the whole endpoint down.

Port note — supabase-js vs supabase-py error model:
  supabase-js returns `{ data, error }` and never throws for a query error, so
  the TS does `if (error) { report; return }` (fail open) and `if (!data) throw
  429`. supabase-py instead RAISES (postgrest APIError / transport errors) on
  failure and returns a response object with `.data` on success. So the faithful
  translation is: the `if (error)` branch becomes an `except`, and the `!data`
  check stays. Behavior matches: infra error -> open; `rate_limit_hit` returned
  false/None -> 429.
"""

from __future__ import annotations

from typing import Any

from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.logging_config import logger


async def enforce_rate_limit(key: str, client: Any | None = None) -> None:
    supabase = client if client is not None else get_supabase()
    settings = get_settings()

    def _call() -> Any:
        return supabase.rpc(
            "rate_limit_hit",
            {
                "p_key": key,
                "p_window_ms": settings.rate_limit_window_ms,
                "p_max": settings.rate_limit_max_requests,
            },
        ).execute()

    try:
        response = await run_in_threadpool(_call)
    except Exception as error:  # noqa: BLE001 — fail open, mirror TS `if (error) return`
        logger.warning("rate_limit backend error (failing open)", {"error": str(error)})
        return

    data = getattr(response, "data", None)
    if not data:
        raise AppError("Rate limit exceeded", 429, "RATE_LIMIT_EXCEEDED")
