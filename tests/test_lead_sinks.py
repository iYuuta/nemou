"""Tests for the per-client lead-sink layer: GoogleSheetsLeadSink and the
`get_lead_sink` resolver.

NOTE: no lead sink is wired into the webhook pipeline — leads still go to the
`leads` table only. These cover the ready-but-inactive implementation.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

import app.lib.retry as retry_mod
import app.providers.lead_sinks.google_sheets_lead_sink as sheets_mod
from app.domain.entities import (
    BusinessType,
    Client,
    ClientFeatures,
    ClientStatus,
)
from app.errors import AppError
from app.providers.lead_sinks.base import NullLeadSink
from app.providers.lead_sinks.factory import get_lead_sink
from app.providers.lead_sinks.google_sheets_lead_sink import GoogleSheetsLeadSink


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda _s: None)


@pytest.fixture(autouse=True)
def _fake_google_auth(monkeypatch):
    """Stub the RSA signing so tests need no real service-account key."""
    monkeypatch.setattr(
        sheets_mod.crypt.RSASigner, "from_service_account_info", lambda _info: "signer"
    )
    monkeypatch.setattr(sheets_mod.jwt, "encode", lambda _signer, _payload: b"assertion")


_SERVICE_ACCOUNT = json.dumps(
    {"client_email": "bot@project.iam.gserviceaccount.com", "private_key": "-----FAKE-----"}
)


def _client(**overrides) -> Client:
    base = dict(
        id="client-1",
        business_name="Acme",
        business_type=BusinessType.CLOTHING,
        features=ClientFeatures(
            bot_enabled=True,
            voice_enabled=True,
            comment_replies_enabled=True,
            story_reply_enabled=False,
            monthly_message_limit=None,
        ),
        status=ClientStatus.ENABLED,
        human_handoff_method="email",
        owner_id="o",
        owner_email="owner@x.com",
        owner_phone="0600",
        config={},
    )
    base.update(overrides)
    return Client(**base)


def _settings(**overrides):
    base = dict(telegram_bot_token=None, google_service_account_json=_SERVICE_ACCOUNT)
    base.update(overrides)
    return SimpleNamespace(**base)


def _fake_http(monkeypatch, *, append_success=True, token_success=True):
    """Routes the token exchange and the sheet append to one recorder."""
    calls = {"token": [], "append": []}

    def fake_post(url, *, json=None, data=None, headers=None, params=None):
        if url == sheets_mod._TOKEN_URL:
            calls["token"].append(data)
            if not token_success:
                return SimpleNamespace(is_success=False, json=lambda: {})
            return SimpleNamespace(
                is_success=True,
                json=lambda: {"access_token": "ya29.token", "expires_in": 3600},
            )
        calls["append"].append(
            {"url": url, "json": json, "headers": headers, "params": params}
        )
        return SimpleNamespace(is_success=append_success)

    monkeypatch.setattr(sheets_mod.httpx, "post", fake_post)
    return calls


# --- GoogleSheetsLeadSink -----------------------------------------------------


def test_push_lead_appends_a_json_row_by_default(monkeypatch):
    calls = _fake_http(monkeypatch)
    sink = GoogleSheetsLeadSink(spreadsheet_id="sheet-1", settings=_settings())

    sink.push_lead({"name": "Sam", "phone": "0600"})

    assert len(calls["append"]) == 1
    append = calls["append"][0]
    assert "sheet-1" in append["url"] and "Leads!A1:append" in append["url"]
    assert append["headers"]["Authorization"] == "Bearer ya29.token"
    row = append["json"]["values"][0]
    # [timestamp, json-blob] — key order across leads isn't stable, so the
    # whole payload goes in one cell unless explicit columns are configured.
    assert json.loads(row[1]) == {"name": "Sam", "phone": "0600"}


def test_push_lead_uses_configured_columns_in_order(monkeypatch):
    calls = _fake_http(monkeypatch)
    sink = GoogleSheetsLeadSink(
        spreadsheet_id="sheet-1",
        sheet_name="Inbound",
        columns=["phone", "name", "missing"],
        settings=_settings(),
    )

    sink.push_lead({"name": "Sam", "phone": "0600", "extra": "ignored"})

    append = calls["append"][0]
    assert "Inbound!A1:append" in append["url"]
    row = append["json"]["values"][0]
    assert row[1:] == ["0600", "Sam", ""]


def test_push_lead_json_encodes_nested_values(monkeypatch):
    calls = _fake_http(monkeypatch)
    sink = GoogleSheetsLeadSink(
        spreadsheet_id="sheet-1", columns=["products"], settings=_settings()
    )

    sink.push_lead({"products": [{"id": "p1"}]})

    assert calls["append"][0]["json"]["values"][0][1] == '[{"id": "p1"}]'


def test_push_lead_noops_without_a_spreadsheet_id(monkeypatch):
    calls = _fake_http(monkeypatch)

    GoogleSheetsLeadSink(spreadsheet_id=None, settings=_settings()).push_lead({"a": 1})

    assert calls["append"] == [] and calls["token"] == []


def test_push_lead_noops_without_platform_credentials(monkeypatch):
    calls = _fake_http(monkeypatch)
    sink = GoogleSheetsLeadSink(
        spreadsheet_id="sheet-1", settings=_settings(google_service_account_json=None)
    )

    sink.push_lead({"a": 1})

    assert calls["append"] == [] and calls["token"] == []


def test_push_lead_raises_when_the_append_fails(monkeypatch):
    _fake_http(monkeypatch, append_success=False)
    sink = GoogleSheetsLeadSink(spreadsheet_id="sheet-1", settings=_settings())

    with pytest.raises(AppError) as exc:
        sink.push_lead({"a": 1})
    assert exc.value.code == "SHEETS_LEAD_PUSH_FAILED"


def test_push_lead_raises_when_the_token_exchange_fails(monkeypatch):
    _fake_http(monkeypatch, token_success=False)
    sink = GoogleSheetsLeadSink(spreadsheet_id="sheet-1", settings=_settings())

    with pytest.raises(AppError) as exc:
        sink.push_lead({"a": 1})
    assert exc.value.code == "SHEETS_AUTH_FAILED"


def test_access_token_is_cached_across_pushes(monkeypatch):
    calls = _fake_http(monkeypatch)
    sink = GoogleSheetsLeadSink(spreadsheet_id="sheet-1", settings=_settings())

    sink.push_lead({"a": 1})
    sink.push_lead({"a": 2})

    assert len(calls["token"]) == 1
    assert len(calls["append"]) == 2


# --- get_lead_sink ------------------------------------------------------------


def test_get_lead_sink_builds_sheets_from_the_client_row():
    client = _client(
        lead_sink_type="GOOGLE_SHEETS",
        lead_sink_config={
            "spreadsheet_id": "sheet-9",
            "sheet_name": "Q3",
            "columns": ["name", "phone"],
        },
    )

    sink = get_lead_sink(client)

    assert isinstance(sink, GoogleSheetsLeadSink)
    assert sink._spreadsheet_id == "sheet-9"
    assert sink._sheet_name == "Q3"
    assert sink._columns == ["name", "phone"]


def test_get_lead_sink_defaults_the_sheet_name():
    client = _client(
        lead_sink_type="GOOGLE_SHEETS", lead_sink_config={"spreadsheet_id": "sheet-9"}
    )

    sink = get_lead_sink(client)

    assert sink._sheet_name == "Leads"
    assert sink._columns is None


def test_get_lead_sink_falls_back_to_null_when_unset():
    # Every client today: leads go to the DB only.
    assert isinstance(get_lead_sink(_client()), NullLeadSink)


def test_get_lead_sink_falls_back_to_null_on_unknown_type():
    client = _client(lead_sink_type="CARRIER_PIGEON", lead_sink_config={})

    assert isinstance(get_lead_sink(client), NullLeadSink)


def test_null_lead_sink_push_is_a_noop():
    assert NullLeadSink().push_lead({"a": 1}) is None
