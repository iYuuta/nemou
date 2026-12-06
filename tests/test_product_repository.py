"""NEW tests for the ported SupabaseProductRepository (bot-facing reads)."""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.repositories.product_repository import SupabaseProductRepository


def _row(id_: str, name: str = "Prod"):
    return {
        "id": id_,
        "client_id": "c1",
        "name": name,
        "product_type": "CLOTHING",
        "price": None,
        "status": "AVAILABLE",
        "image_urls": [],
        "metadata": {},
    }


# --- list_available_names --------------------------------------------------


def test_list_available_names_maps_id_and_name(db):
    db.push([{"id": 1, "name": "A"}, {"id": 2, "name": "B"}])
    repo = SupabaseProductRepository(client=db)
    assert repo.list_available_names("c1") == [
        {"id": "1", "name": "A"},
        {"id": "2", "name": "B"},
    ]


def test_list_available_names_empty_ok(db):
    db.push([])
    repo = SupabaseProductRepository(client=db)
    assert repo.list_available_names("c1") == []


def test_list_available_names_error_raises(db):
    db.push_error(code="08006")
    repo = SupabaseProductRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.list_available_names("c1")
    assert exc.value.status_code == 500
    assert exc.value.code == "PRODUCT_LIST_FAILED"


def test_list_available_names_null_data_raises(db):
    db.push(None)
    repo = SupabaseProductRepository(client=db)
    with pytest.raises(AppError):
        repo.list_available_names("c1")


# --- list_available_by_ids -------------------------------------------------


def test_list_available_by_ids_empty_ids_no_query(db):
    repo = SupabaseProductRepository(client=db)
    assert repo.list_available_by_ids("c1", []) == []
    # short-circuits before touching the DB.
    assert db.calls == []


def test_list_available_by_ids_preserves_requested_order(db):
    # DB returns p2 then p1; requested order is [p1, p2] -> must reorder.
    db.push([_row("p2", "Two"), _row("p1", "One")])
    repo = SupabaseProductRepository(client=db)
    result = repo.list_available_by_ids("c1", ["p1", "p2"])
    assert [p.id for p in result] == ["p1", "p2"]


def test_list_available_by_ids_drops_missing(db):
    db.push([_row("p1")])  # p3 not returned
    repo = SupabaseProductRepository(client=db)
    result = repo.list_available_by_ids("c1", ["p1", "p3"])
    assert [p.id for p in result] == ["p1"]


def test_list_available_by_ids_error_raises(db):
    db.push_error(code="08006")
    repo = SupabaseProductRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.list_available_by_ids("c1", ["p1"])
    assert exc.value.code == "PRODUCT_LIST_FAILED"
