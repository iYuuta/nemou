"""Tests for SupabaseConversationRepository + SupabaseMessageRepository.

New tests (source has none). They exercise the repo branching against the
simulated supabase-py client: the 24h rollover, concurrent-insert recovery, the
atomic-merge-RPC-vs-fallback split, and message list ordering.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from app.domain.entities import ChannelType, ConversationState, MessageDirection
from app.errors import AppError
from app.lib.timefmt import now_iso
from app.repositories.conversation_repository import (
    SupabaseConversationRepository,
    SupabaseMessageRepository,
)
from tests.conftest import FakeDb


def _conv_row(**overrides):
    row = {
        "id": "conv_1",
        "client_id": "client_1",
        "client_channel_id": "chan_1",
        "channel": "INSTAGRAM",
        "external_user_id": "CUST_1",
        "state": "NEW",
        "metadata": {},
        "created_at": "2024-06-01T00:00:00+00:00",
        "updated_at": now_iso(),
    }
    row.update(overrides)
    return row


def _msg_row(**overrides):
    row = {
        "id": "m1",
        "conversation_id": "conv_1",
        "client_id": "client_1",
        "channel": "INSTAGRAM",
        "direction": "INBOUND",
        "text": "hi",
        "metadata": {},
        "external_message_id": None,
        "created_at": "2024-06-01T00:00:00+00:00",
    }
    row.update(overrides)
    return row


def _conv_repo(db: FakeDb) -> SupabaseConversationRepository:
    return SupabaseConversationRepository(client=db)


def _msg_repo(db: FakeDb) -> SupabaseMessageRepository:
    return SupabaseMessageRepository(client=db)


ARGS = dict(
    client_id="client_1",
    client_channel_id="chan_1",
    channel=ChannelType.INSTAGRAM,
    external_user_id="CUST_1",
)


# --- find_or_create ------------------------------------------------------------


def test_find_or_create_returns_existing_recent() -> None:
    db = FakeDb().push(data=_conv_row())  # existing, updated just now
    conv = _conv_repo(db).find_or_create_by_external_user(**ARGS)
    assert conv.id == "conv_1"
    assert len(db.calls) == 1  # only the existing-select; no insert


def test_find_or_create_rolls_over_after_24h() -> None:
    old = (datetime.now(timezone.utc) - timedelta(hours=30)).isoformat()
    db = FakeDb()
    db.push(data=_conv_row(updated_at=old))  # existing, stale
    db.push(data=[])  # reset_conversation UPDATE
    db.push(data=_conv_row(state="NEW", metadata={"resetAt": "2024-06-02T00:00:00Z"}))  # reload
    conv = _conv_repo(db).find_or_create_by_external_user(**ARGS)
    assert conv.state is ConversationState.NEW
    assert conv.metadata["resetAt"] == "2024-06-02T00:00:00Z"
    # existing-select, reset-update, reload-select
    assert len(db.calls) == 3
    assert db.calls[1]["op"] == "update"
    assert db.calls[1]["payload"]["state"] == "NEW"
    assert db.calls[1]["payload"]["metadata"] == {"resetAt": db.calls[1]["payload"]["metadata"]["resetAt"]}


def test_find_or_create_inserts_when_absent() -> None:
    db = FakeDb()
    db.push(data=None)  # existing-select -> none
    db.push(data=[_conv_row()])  # insert returns representation (list)
    conv = _conv_repo(db).find_or_create_by_external_user(**ARGS)
    assert conv.id == "conv_1"
    assert db.calls[1]["op"] == "insert"
    assert db.calls[1]["payload"]["state"] == "NEW"
    assert db.calls[1]["payload"]["channel"] == "INSTAGRAM"


def test_find_or_create_recovers_from_concurrent_insert_23505() -> None:
    db = FakeDb()
    db.push(data=None)  # existing-select -> none
    db.push_error(code="23505")  # insert loses the race
    db.push(data=_conv_row())  # retry read finds the winner's row
    conv = _conv_repo(db).find_or_create_by_external_user(**ARGS)
    assert conv.id == "conv_1"
    assert len(db.calls) == 3


def test_find_or_create_insert_other_error_raises() -> None:
    db = FakeDb()
    db.push(data=None)
    db.push_error(code="42P01")
    with pytest.raises(AppError) as exc:
        _conv_repo(db).find_or_create_by_external_user(**ARGS)
    assert exc.value.code == "CONVERSATION_CREATE_FAILED"


# --- update_state / reset ------------------------------------------------------


def test_update_state() -> None:
    db = FakeDb().push(data=[])
    _conv_repo(db).update_state("conv_1", ConversationState.BROWSING)
    call = db.calls[0]
    assert call["op"] == "update"
    assert call["payload"]["state"] == "BROWSING"
    assert "updated_at" in call["payload"]
    assert ("id", "conv_1") in {op[1] for op in call["ops"] if op[0] == "eq"}


def test_reset_conversation_replaces_metadata() -> None:
    db = FakeDb().push(data=[])
    _conv_repo(db).reset_conversation("conv_1")
    payload = db.calls[0]["payload"]
    assert payload["state"] == "NEW"
    assert set(payload["metadata"].keys()) == {"resetAt"}  # full replace, not merge


# --- update_metadata -----------------------------------------------------------


def test_update_metadata_uses_atomic_rpc() -> None:
    db = FakeDb().push()  # rpc succeeds
    _conv_repo(db).update_metadata("conv_1", {"leadData": {"phone": "0600"}})
    assert len(db.calls) == 1
    assert db.calls[0]["rpc"] == "merge_conversation_metadata"
    assert db.calls[0]["params"] == {
        "p_id": "conv_1",
        "p_patch": {"leadData": {"phone": "0600"}},
    }


def test_update_metadata_falls_back_to_read_merge_write() -> None:
    db = FakeDb()
    db.push_error(message="function does not exist")  # rpc unavailable
    db.push(data={"metadata": {"leadData": {"name": "Sam"}, "resetAt": "t0"}})  # read
    db.push(data=[])  # update
    _conv_repo(db).update_metadata("conv_1", {"leadData": {"phone": "0600"}})
    assert len(db.calls) == 3
    merged = db.calls[2]["payload"]["metadata"]
    # top-level-key shallow merge (patch wins on conflicting keys)
    assert merged == {"leadData": {"phone": "0600"}, "resetAt": "t0"}


# --- messages ------------------------------------------------------------------


def test_message_append_returns_mapped() -> None:
    db = FakeDb().push(data=[_msg_row(direction="OUTBOUND", text="salam")])
    msg = _msg_repo(db).append(
        conversation_id="conv_1",
        client_id="client_1",
        channel=ChannelType.INSTAGRAM,
        direction=MessageDirection.OUTBOUND,
        text="salam",
    )
    assert msg.direction is MessageDirection.OUTBOUND
    assert msg.text == "salam"
    payload = db.calls[0]["payload"]
    assert payload["direction"] == "OUTBOUND"
    assert payload["external_message_id"] is None
    assert payload["metadata"] == {}


def test_message_append_empty_result_raises() -> None:
    db = FakeDb().push(data=[])  # insert returned nothing
    with pytest.raises(AppError) as exc:
        _msg_repo(db).append(
            conversation_id="conv_1",
            client_id="client_1",
            channel=ChannelType.INSTAGRAM,
            direction=MessageDirection.INBOUND,
            text="hi",
        )
    assert exc.value.code == "MESSAGE_APPEND_FAILED"


def test_count_inbound_since() -> None:
    db = FakeDb().push(count=7)
    n = _msg_repo(db).count_inbound_since("client_1", "2024-06-01T00:00:00Z")
    assert n == 7
    ops = db.calls[0]["ops"]
    assert ("eq", ("direction", "INBOUND")) in ops
    assert ("gte", ("created_at", "2024-06-01T00:00:00Z")) in ops


def test_list_recent_reverses_to_chronological() -> None:
    db = FakeDb().push(data=[_msg_row(id="m2", text="second"), _msg_row(id="m1", text="first")])
    msgs = _msg_repo(db).list_recent("conv_1", 15)
    # DB returns newest-first; repo reverses -> oldest-first
    assert [m.id for m in msgs] == ["m1", "m2"]


def test_list_recent_applies_since_filter() -> None:
    db = FakeDb().push(data=[])
    _msg_repo(db).list_recent("conv_1", 15, since="2024-06-01T00:00:00Z")
    ops = db.calls[0]["ops"]
    assert ("gt", ("created_at", "2024-06-01T00:00:00Z")) in ops
