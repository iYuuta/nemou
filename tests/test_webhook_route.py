"""Route-level tests for /api/webhook (port of app/api/webhook/route.ts).

The rate-limit backend is faked out by monkeypatching the `get_supabase` symbol
used inside app.lib.rate_limit.
"""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

import app.lib.rate_limit as rate_limit_module
from app.main import app
from tests.conftest import FakeSupabase, VERIFY_TOKEN, sign


@pytest.fixture
def client(monkeypatch) -> TestClient:
    # Rate limiter always allows, without touching a real DB.
    monkeypatch.setattr(rate_limit_module, "get_supabase", lambda: FakeSupabase(data=True))
    return TestClient(app)


# --- GET verification handshake ------------------------------------------------


def test_get_verify_success(client: TestClient) -> None:
    resp = client.get(
        "/api/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": VERIFY_TOKEN,
            "hub.challenge": "challenge-123",
        },
    )
    assert resp.status_code == 200
    assert resp.text == "challenge-123"


def test_get_verify_wrong_token_403(client: TestClient) -> None:
    resp = client.get(
        "/api/webhook",
        params={
            "hub.mode": "subscribe",
            "hub.verify_token": "wrong",
            "hub.challenge": "x",
        },
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "WEBHOOK_FORBIDDEN"


def test_get_verify_missing_params_400(client: TestClient) -> None:
    resp = client.get("/api/webhook", params={"hub.mode": "subscribe"})
    assert resp.status_code == 400
    assert resp.json()["code"] == "VALIDATION_ERROR"


# --- POST ingestion ------------------------------------------------------------


def _dm_payload() -> dict:
    return {
        "object": "instagram",
        "entry": [
            {
                "id": "PAGE_1",
                "messaging": [
                    {
                        "recipient": {"id": "PAGE_1"},
                        "sender": {"id": "CUST_1"},
                        "message": {"mid": "m1", "text": "hi"},
                        "timestamp": 1_700_000_000_000,
                    }
                ],
            }
        ],
    }


def test_post_valid_signature_acks_immediately(client: TestClient) -> None:
    # Processing (ingest -> debounce -> reply) is dispatched to the async
    # buffer as a background task and NOT awaited here — see webhook_buffer.py
    # and test_webhook_buffer.py for the actual pipeline behavior. The route
    # only needs to ack fast.
    raw = json.dumps(_dm_payload()).encode()
    resp = client.post(
        "/api/webhook",
        content=raw,
        headers={"x-hub-signature-256": sign(raw), "content-type": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}


def test_post_invalid_signature_403(client: TestClient) -> None:
    raw = json.dumps(_dm_payload()).encode()
    resp = client.post(
        "/api/webhook",
        content=raw,
        headers={"x-hub-signature-256": "sha256=deadbeef", "content-type": "application/json"},
    )
    assert resp.status_code == 403
    assert resp.json()["code"] == "INVALID_SIGNATURE"


def test_post_missing_signature_403(client: TestClient) -> None:
    raw = json.dumps(_dm_payload()).encode()
    resp = client.post("/api/webhook", content=raw, headers={"content-type": "application/json"})
    assert resp.status_code == 403
    assert resp.json()["code"] == "INVALID_SIGNATURE"


def test_post_comment_payload_parses(client: TestClient) -> None:
    payload = {
        "object": "instagram",
        "entry": [
            {
                "id": "BIZ_1",
                "time": 1_700_000_000,
                "changes": [
                    {
                        "field": "comments",
                        "value": {
                            "id": "c1",
                            "text": "chhal taman?",
                            "from": {"id": "CUST_9", "username": "u"},
                        },
                    }
                ],
            }
        ],
    }
    raw = json.dumps(payload).encode()
    resp = client.post(
        "/api/webhook",
        content=raw,
        headers={"x-hub-signature-256": sign(raw), "content-type": "application/json"},
    )
    assert resp.status_code == 200
    assert resp.json() == {"ok": True}
