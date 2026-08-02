"""Shared test setup.

Env vars are set BEFORE any `app.*` import so `get_settings()` (lru-cached, and
requiring META_APP_SECRET) can be constructed on first use inside a request.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from types import SimpleNamespace
from typing import Any

os.environ.setdefault("META_APP_SECRET", "test-app-secret")
os.environ.setdefault("WEBHOOK_VERIFY_TOKEN", "test-verify-token")
os.environ.setdefault("NODE_ENV", "test")

import pytest  # noqa: E402

APP_SECRET = os.environ["META_APP_SECRET"]
VERIFY_TOKEN = os.environ["WEBHOOK_VERIFY_TOKEN"]


def sign(payload: bytes, secret: str = APP_SECRET) -> str:
    """Produce a valid `x-hub-signature-256` header value for `payload`."""
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class FakeSupabase:
    """Minimal stand-in for the supabase-py client's `.rpc(...).execute()`.

    `data` is what `.execute().data` returns; if `raises` is set, `.execute()`
    raises it (to exercise the fail-open path).
    """

    def __init__(self, data: Any = True, raises: Exception | None = None) -> None:
        self.data = data
        self.raises = raises
        self.calls: list[tuple[str, dict]] = []

    def rpc(self, name: str, params: dict) -> "FakeSupabase":
        self.calls.append((name, params))
        return self

    def execute(self) -> Any:
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(data=self.data)


@pytest.fixture
def fake_supabase() -> FakeSupabase:
    return FakeSupabase(data=True)


# --- Richer fake for the repository tests -------------------------------------
# Simulates the supabase-py fluent query builder. Every DB round-trip ends in
# `.execute()`, so a single FIFO of programmed outcomes (pushed in call order)
# drives the responses; `.calls` records each query for assertions.


class FakeApiError(Exception):
    """Stands in for postgrest.APIError — duck-typed `.code` is what the repos read."""

    def __init__(self, message: str = "", code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


class FakeResponse:
    def __init__(self, data: Any = None, count: int | None = None) -> None:
        self.data = data
        self.count = count


class _FakeQuery:
    def __init__(self, client: "FakeDb", *, table: str | None = None, rpc: str | None = None) -> None:
        self.client = client
        self.record: dict[str, Any] = {"table": table, "rpc": rpc, "ops": []}

    def _rec(self, name: str, *args: Any) -> "_FakeQuery":
        self.record["ops"].append((name, args))
        return self

    def select(self, *args: Any, **kwargs: Any) -> "_FakeQuery":
        self.record.setdefault("op", "select")
        self.record["ops"].append(("select", args, kwargs))
        return self

    def insert(self, payload: Any, **_: Any) -> "_FakeQuery":
        self.record["op"] = "insert"
        self.record["payload"] = payload
        return self

    def update(self, payload: Any, **_: Any) -> "_FakeQuery":
        self.record["op"] = "update"
        self.record["payload"] = payload
        return self

    def delete(self, **_: Any) -> "_FakeQuery":
        self.record["op"] = "delete"
        return self

    def eq(self, *a: Any) -> "_FakeQuery":
        return self._rec("eq", *a)

    def gt(self, *a: Any) -> "_FakeQuery":
        return self._rec("gt", *a)

    def gte(self, *a: Any) -> "_FakeQuery":
        return self._rec("gte", *a)

    def contains(self, *a: Any) -> "_FakeQuery":
        return self._rec("contains", *a)

    def in_(self, *a: Any) -> "_FakeQuery":
        return self._rec("in_", *a)

    def or_(self, *a: Any) -> "_FakeQuery":
        return self._rec("or_", *a)

    def order(self, *a: Any, **k: Any) -> "_FakeQuery":
        self.record["ops"].append(("order", a, k))
        return self

    def limit(self, *a: Any) -> "_FakeQuery":
        return self._rec("limit", *a)

    def single(self) -> "_FakeQuery":
        self.record["single"] = "single"
        return self

    def maybe_single(self) -> "_FakeQuery":
        self.record["single"] = "maybe_single"
        return self

    def execute(self) -> FakeResponse | None:
        self.client.calls.append(self.record)
        if not self.client.queue:
            raise AssertionError("FakeDb: no queued outcome for .execute()")
        item = self.client.queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        # Real postgrest-py's maybe_single().execute() returns None (not a
        # response object) on zero rows — mirror that so tests exercise the
        # same shape production code sees, instead of always getting a
        # FakeResponse(data=None) that masks the real driver behavior.
        if self.record.get("single") == "maybe_single" and getattr(item, "data", None) is None:
            return None
        return item


class FakeDb:
    def __init__(self) -> None:
        self.queue: list[Any] = []
        self.calls: list[dict] = []

    def table(self, name: str) -> _FakeQuery:
        return _FakeQuery(self, table=name)

    def from_(self, name: str) -> _FakeQuery:
        return _FakeQuery(self, table=name)

    def rpc(self, name: str, params: Any = None) -> _FakeQuery:
        q = _FakeQuery(self, rpc=name)
        q.record["params"] = params
        return q

    # convenience programmers
    def push(self, data: Any = None, count: int | None = None) -> "FakeDb":
        self.queue.append(FakeResponse(data, count))
        return self

    def push_error(self, code: str | None = None, message: str = "") -> "FakeDb":
        self.queue.append(FakeApiError(message, code))
        return self


@pytest.fixture
def db() -> FakeDb:
    return FakeDb()
