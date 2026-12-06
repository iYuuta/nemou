"""NEW tests for the bot-facing repos: Client/Agent/ClientLeadField/Lead.

Each repo is a thin read/create slice (full CRUD stays in the dashboard, out of
bot-logic scope) — these tests cover the one method each actually exposes.
"""

from __future__ import annotations

import pytest

from app.errors import AppError
from app.repositories.agent_repository import SupabaseAgentRepository
from app.repositories.client_lead_field_repository import SupabaseClientLeadFieldRepository
from app.repositories.client_repository import SupabaseClientRepository
from app.repositories.lead_repository import SupabaseLeadRepository


# --- SupabaseClientRepository.find_by_id ------------------------------------


def _client_row(**overrides):
    base = {
        "id": "client-1", "business_name": "Acme", "business_type": "CLOTHING",
        "config": {}, "features": {}, "status": "ENABLED",
        "human_handoff_method": "email", "owner_id": "o1",
        "owner_email": "o@x.com", "owner_phone": "0600",
        "created_at": "t", "updated_at": "t",
    }
    base.update(overrides)
    return base


def test_client_find_by_id_maps_found_row(db):
    db.push(_client_row())
    repo = SupabaseClientRepository(client=db)
    result = repo.find_by_id("client-1")
    assert result.id == "client-1"
    assert result.business_name == "Acme"
    assert db.calls[-1]["single"] == "maybe_single"


def test_client_find_by_id_not_found_returns_none(db):
    db.push(None)
    repo = SupabaseClientRepository(client=db)
    assert repo.find_by_id("client-1") is None


def test_client_find_by_id_error_raises_502(db):
    db.push_error(code="08006")
    repo = SupabaseClientRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.find_by_id("client-1")
    assert exc.value.status_code == 500
    assert exc.value.code == "CLIENT_READ_FAILED"


# --- SupabaseAgentRepository.find_active_by_client_id -----------------------


def _agent_row(**overrides):
    base = {
        "id": "agent-1", "client_id": "client-1", "name": "Bot", "model": "gemini-1.5-pro",
        "temperature": 0.2, "max_tokens": 1000, "enabled": True, "created_at": "t",
    }
    base.update(overrides)
    return base


def test_agent_find_active_maps_found_row(db):
    db.push(_agent_row())
    repo = SupabaseAgentRepository(client=db)
    result = repo.find_active_by_client_id("client-1")
    assert result.id == "agent-1"
    call = db.calls[-1]
    assert ("eq", ("enabled", True)) in call["ops"]
    assert ("limit", (1,)) in call["ops"]


def test_agent_find_active_none_returns_none(db):
    db.push(None)
    repo = SupabaseAgentRepository(client=db)
    assert repo.find_active_by_client_id("client-1") is None


def test_agent_find_active_error_raises_502(db):
    db.push_error(code="08006")
    repo = SupabaseAgentRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.find_active_by_client_id("client-1")
    assert exc.value.code == "AGENT_LOAD_FAILED"


# --- SupabaseClientLeadFieldRepository.list_by_client_id --------------------


def _field_row(**overrides):
    base = {
        "id": "f1", "client_id": "client-1", "field_key": "phone", "label": "Phone",
        "field_type": "text", "is_required": True, "sort_order": 0, "created_at": "t",
    }
    base.update(overrides)
    return base


def test_lead_field_list_maps_rows_in_order(db):
    db.push([_field_row(id="f1", sort_order=0), _field_row(id="f2", sort_order=1)])
    repo = SupabaseClientLeadFieldRepository(client=db)
    result = repo.list_by_client_id("client-1")
    assert [f.id for f in result] == ["f1", "f2"]
    call = db.calls[-1]
    order_ops = [op for op in call["ops"] if op[0] == "order"]
    assert order_ops[0][1] == ("sort_order",)
    assert order_ops[1][1] == ("created_at",)


def test_lead_field_list_empty_is_not_an_error(db):
    db.push([])
    repo = SupabaseClientLeadFieldRepository(client=db)
    assert repo.list_by_client_id("client-1") == []


def test_lead_field_list_none_data_raises(db):
    db.push(None)
    repo = SupabaseClientLeadFieldRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.list_by_client_id("client-1")
    assert exc.value.code == "CLIENT_LEAD_FIELD_LIST_FAILED"


def test_lead_field_list_query_error_raises(db):
    db.push_error(code="08006")
    repo = SupabaseClientLeadFieldRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.list_by_client_id("client-1")
    assert exc.value.code == "CLIENT_LEAD_FIELD_LIST_FAILED"


# --- SupabaseLeadRepository.create_lead --------------------------------------


def _lead_row(**overrides):
    base = {
        "id": "lead-1", "client_id": "client-1", "conversation_id": "conv-1",
        "lead_type": "LEAD", "lead_data": {"phone": "0600"}, "status": "NEW",
        "created_at": "t", "updated_at": "t",
    }
    base.update(overrides)
    return base


def test_create_lead_inserts_lead_type_and_maps_result(db):
    db.push([_lead_row()])
    repo = SupabaseLeadRepository(client=db)

    result = repo.create_lead(client_id="client-1", conversation_id="conv-1", data={"phone": "0600"})

    assert result.id == "lead-1"
    call = db.calls[-1]
    assert call["payload"] == {
        "client_id": "client-1", "conversation_id": "conv-1",
        "lead_type": "LEAD", "lead_data": {"phone": "0600"},
    }


def test_create_lead_empty_result_raises():
    class EmptyDb:
        def table(self, name):
            return self

        def insert(self, payload):
            return self

        def execute(self):
            from types import SimpleNamespace
            return SimpleNamespace(data=[])

    repo = SupabaseLeadRepository(client=EmptyDb())
    with pytest.raises(AppError) as exc:
        repo.create_lead(client_id="c1", conversation_id="conv-1", data={})
    assert exc.value.code == "LEAD_CREATE_FAILED"


def test_create_lead_db_error_raises_and_logs(db):
    db.push_error(code="08006")
    repo = SupabaseLeadRepository(client=db)
    with pytest.raises(AppError) as exc:
        repo.create_lead(client_id="c1", conversation_id="conv-1", data={})
    assert exc.value.code == "LEAD_CREATE_FAILED"
