"""NEW tests for the ported SupabaseNotificationRepository."""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.repositories.notification_repository import SupabaseNotificationRepository


def _row(**overrides):
    base = {
        "id": "n1", "client_id": "client-1", "lead_id": "lead-1", "type": "EMAIL",
        "subject": "New lead", "body": "details", "delivered_at": None, "created_at": "t",
    }
    base.update(overrides)
    return base


def test_create_inserts_and_maps(db):
    db.push([_row()])
    repo = SupabaseNotificationRepository(client=db)

    result = repo.create(
        client_id="client-1", lead_id="lead-1", type="EMAIL", subject="New lead", body="details"
    )

    assert result.id == "n1"
    assert result.type == "EMAIL"
    assert db.calls[-1]["payload"] == {
        "client_id": "client-1", "lead_id": "lead-1", "type": "EMAIL",
        "subject": "New lead", "body": "details",
    }


def test_create_empty_result_raises(db):
    db.push([])
    repo = SupabaseNotificationRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.create(client_id="c1", lead_id=None, type="DASHBOARD", subject="s", body="b")
    assert exc.value.code == "NOTIFICATION_CREATE_FAILED"


def test_create_db_error_raises(db):
    db.push_error(code="08006")
    repo = SupabaseNotificationRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.create(client_id="c1", lead_id=None, type="DASHBOARD", subject="s", body="b")
    assert exc.value.code == "NOTIFICATION_CREATE_FAILED"
