"""NEW tests for the ported SupabaseClientChannelRepository (resolution slice)."""

from __future__ import annotations

import pytest

from app.domain.entities import ChannelType
from app.errors import AppError
from app.repositories.client_channel_repository import SupabaseClientChannelRepository


def _row(**overrides):
    base = {
        "id": "chan-1",
        "client_id": "client-1",
        "channel_type": "INSTAGRAM",
        "external_id": "PAGE_1",
        "page_id": "PAGE_1",
        "access_token": "plaintext-token",
        "token_expires_at": None,
        "status": "ACTIVE",
        "created_at": "2026-01-01T00:00:00Z",
        "updated_at": "2026-01-01T00:00:00Z",
    }
    base.update(overrides)
    return base


# --- find_by_type_and_external_id -------------------------------------------


def test_find_by_type_and_external_id_maps_found_row(db):
    db.push(_row())
    repo = SupabaseClientChannelRepository(client=db)

    result = repo.find_by_type_and_external_id(ChannelType.INSTAGRAM, "PAGE_1")

    assert result.id == "chan-1"
    assert result.access_token == "plaintext-token"
    call = db.calls[-1]
    assert call["table"] == "client_channels"
    assert ("eq", ("channel_type", "INSTAGRAM")) in call["ops"]
    assert ("eq", ("external_id", "PAGE_1")) in call["ops"]
    assert ("eq", ("status", "ACTIVE")) in call["ops"]
    assert call["single"] == "maybe_single"


def test_find_by_type_and_external_id_not_found_returns_none(db):
    db.push(None)
    repo = SupabaseClientChannelRepository(client=db)
    assert repo.find_by_type_and_external_id(ChannelType.INSTAGRAM, "PAGE_1") is None


def test_find_by_type_and_external_id_query_error_raises_502(db):
    db.push_error(code="08006")
    repo = SupabaseClientChannelRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.find_by_type_and_external_id(ChannelType.INSTAGRAM, "PAGE_1")
    assert exc.value.status_code == 500
    assert exc.value.code == "CHANNEL_RESOLVE_FAILED"


# --- find_by_type_and_any_identifier ----------------------------------------


def test_find_by_type_and_any_identifier_builds_or_filter_both_columns(db):
    db.push(_row())
    repo = SupabaseClientChannelRepository(client=db)

    result = repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, ["PAGE_1", "USER_2"])

    assert result.id == "chan-1"
    call = db.calls[-1]
    or_calls = [op for op in call["ops"] if op[0] == "or_"]
    assert len(or_calls) == 1
    assert or_calls[0][1] == (
        "external_id.eq.PAGE_1,page_id.eq.PAGE_1,external_id.eq.USER_2,page_id.eq.USER_2",
    )


def test_find_by_type_and_any_identifier_dedupes_identifiers(db):
    db.push(_row())
    repo = SupabaseClientChannelRepository(client=db)
    repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, ["PAGE_1", "PAGE_1"])
    or_calls = [op for op in db.calls[-1]["ops"] if op[0] == "or_"]
    assert or_calls[0][1] == ("external_id.eq.PAGE_1,page_id.eq.PAGE_1",)


def test_find_by_type_and_any_identifier_filters_unsafe_ids(db):
    db.push(_row())
    repo = SupabaseClientChannelRepository(client=db)
    repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, ["ok-id_1", "bad id!", "also,bad"])
    or_calls = [op for op in db.calls[-1]["ops"] if op[0] == "or_"]
    assert or_calls[0][1] == ("external_id.eq.ok-id_1,page_id.eq.ok-id_1",)


def test_find_by_type_and_any_identifier_empty_after_filtering_skips_query(db):
    repo = SupabaseClientChannelRepository(client=db)
    result = repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, ["bad id!"])
    assert result is None
    assert db.calls == []  # never hit the DB


def test_find_by_type_and_any_identifier_no_identifiers_skips_query(db):
    repo = SupabaseClientChannelRepository(client=db)
    assert repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, []) is None
    assert db.calls == []


def test_find_by_type_and_any_identifier_not_found_returns_none(db):
    db.push(None)
    repo = SupabaseClientChannelRepository(client=db)
    assert repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, ["PAGE_1"]) is None


def test_find_by_type_and_any_identifier_query_error_raises_502(db):
    db.push_error(code="08006")
    repo = SupabaseClientChannelRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.find_by_type_and_any_identifier(ChannelType.INSTAGRAM, ["PAGE_1"])
    assert exc.value.status_code == 500
    assert exc.value.code == "CHANNEL_RESOLVE_FAILED"
