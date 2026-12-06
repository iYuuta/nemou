"""Tests for app.lib.rate_limit (port of lib/rate-limit.ts)."""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.lib.rate_limit import enforce_rate_limit
from tests.conftest import FakeSupabase


async def test_within_limit_does_not_raise() -> None:
    fake = FakeSupabase(data=True)
    await enforce_rate_limit("webhook:P:C", client=fake)
    assert fake.calls[0][0] == "rate_limit_hit"
    assert fake.calls[0][1]["p_key"] == "webhook:P:C"
    assert fake.calls[0][1]["p_max"] == 120
    assert fake.calls[0][1]["p_window_ms"] == 60000


async def test_over_limit_raises_429() -> None:
    fake = FakeSupabase(data=False)
    with pytest.raises(AppError) as exc:
        await enforce_rate_limit("k", client=fake)
    assert exc.value.status_code == 429
    assert exc.value.code == "RATE_LIMIT_EXCEEDED"


async def test_null_data_raises_429() -> None:
    fake = FakeSupabase(data=None)
    with pytest.raises(AppError) as exc:
        await enforce_rate_limit("k", client=fake)
    assert exc.value.status_code == 429


async def test_backend_error_fails_open() -> None:
    fake = FakeSupabase(raises=RuntimeError("db down"))
    # No exception: a backend hiccup must not take the endpoint down.
    await enforce_rate_limit("k", client=fake)
