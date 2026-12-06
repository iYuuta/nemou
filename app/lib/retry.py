"""Port of lib/retry.ts — generic retry-with-exponential-backoff.

Synchronous (per the provider layer's sync convention). Retries on ANY
exception raised by `fn` — including an `AppError` the callable itself raises
after inspecting a failed HTTP response, exactly like the TS (its `catch`
clause is untyped/generic too). This is deliberately more permissive than the
Gemini provider's own retry logic, which only retries specific 429/503 status
codes — that one carries a structured error type from the SDK; outbound
Instagram Graph API calls here don't, so the source retries indiscriminately.
"""

from __future__ import annotations

import time
from typing import Callable, TypeVar

from app.logging_config import log_error

T = TypeVar("T")


def with_retry(fn: Callable[[], T], *, retries: int = 3, base_delay_ms: int = 200) -> T:
    last_error: Exception | None = None
    for attempt in range(retries):
        try:
            return fn()
        except Exception as error:  # noqa: BLE001 — mirror the TS's untyped catch
            log_error(
                "retry_attempt_failed", {"attempt": attempt + 1, "retries": retries}, error
            )
            last_error = error
            if attempt < retries - 1:
                delay_seconds = (base_delay_ms * (2**attempt)) / 1000
                time.sleep(delay_seconds)
    assert last_error is not None
    raise last_error
