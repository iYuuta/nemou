"""Tests for SupabaseWebhookIdempotencyRepository.

NEW tests — the source (webhook-idempotency-repository.ts) has NO test coverage.
These lock in the claim/release contract the whole idempotency scheme relies on
(the DB UNIQUE constraint that produces 23505 is separately verified against a
real Postgres in tests/integration/). These exercise the repo's HANDLING of that
contract against a simulated supabase-py client; they are not a diff against
pre-existing tests.
"""

from __future__ import annotations

import pytest

from app.domain.entities import ChannelType
from app.errors import AppError
from app.repositories.webhook_idempotency_repository import (
    SupabaseWebhookIdempotencyRepository,
)
from tests.conftest import FakeDb


def _repo(db: FakeDb) -> SupabaseWebhookIdempotencyRepository:
    return SupabaseWebhookIdempotencyRepository(client=db)


def test_claim_first_time_returns_true() -> None:
    db = FakeDb().push(data=[{"id": "row1"}])  # successful insert
    ok = _repo(db).claim_message_id(
        message_id="mid_1", channel_type=ChannelType.INSTAGRAM, channel_identifier="PAGE_1"
    )
    assert ok is True
    call = db.calls[0]
    assert call["table"] == "processed_webhook_ids"
    assert call["op"] == "insert"
    # Enum serialized to its string value in the payload.
    assert call["payload"] == {
        "message_id": "mid_1",
        "channel_type": "INSTAGRAM",
        "channel_identifier": "PAGE_1",
    }


def test_claim_duplicate_returns_false() -> None:
    db = FakeDb().push_error(code="23505")  # unique violation
    ok = _repo(db).claim_message_id(
        message_id="mid_1", channel_type=ChannelType.INSTAGRAM, channel_identifier="PAGE_1"
    )
    assert ok is False


def test_claim_other_error_raises_appError() -> None:
    db = FakeDb().push_error(code="42P01")  # some other pg error
    with pytest.raises(AppError) as exc:
        _repo(db).claim_message_id(
            message_id="mid_1", channel_type=ChannelType.INSTAGRAM, channel_identifier="PAGE_1"
        )
    assert exc.value.code == "WEBHOOK_IDEMPOTENCY_FAILED"
    assert exc.value.status_code == 500


def test_claim_error_without_code_raises() -> None:
    # A driver/transport error with no pg code is not a duplicate -> hard failure.
    db = FakeDb()
    db.queue.append(RuntimeError("connection reset"))
    with pytest.raises(AppError):
        _repo(db).claim_message_id(
            message_id="mid", channel_type=ChannelType.INSTAGRAM, channel_identifier="P"
        )


def test_release_success_issues_scoped_delete() -> None:
    db = FakeDb().push(data=[])
    _repo(db).release_message_id(
        message_id="mid_1", channel_type=ChannelType.INSTAGRAM, channel_identifier="PAGE_1"
    )
    call = db.calls[0]
    assert call["op"] == "delete"
    assert call["table"] == "processed_webhook_ids"
    eqs = {op[1] for op in call["ops"] if op[0] == "eq"}
    assert ("message_id", "mid_1") in eqs
    assert ("channel_type", "INSTAGRAM") in eqs
    assert ("channel_identifier", "PAGE_1") in eqs


def test_release_swallows_errors() -> None:
    # Best-effort: a delete failure must never raise (would mask the original error).
    db = FakeDb().push_error(code="XXXXX")
    _repo(db).release_message_id(
        message_id="mid_1", channel_type=ChannelType.INSTAGRAM, channel_identifier="PAGE_1"
    )  # no exception == pass
