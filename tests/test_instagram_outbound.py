"""NEW tests for InstagramProvider's outbound methods (send_message,
reply_to_comment, send_private_reply_to_comment)."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.providers.channels.instagram as ig
from app.errors import AppError
from app.providers.channels.instagram import InstagramProvider


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    # `ig.time` and `app.lib.retry`'s `time` are the same module object, so
    # this patches sleeps in both the per-image pacing and with_retry's backoff.
    monkeypatch.setattr(ig.time, "sleep", lambda _s: None)


def _ok(json_body=None):
    return SimpleNamespace(is_success=True, status_code=200, json=lambda: json_body or {})


def _fail(status=500, json_body=None):
    def _json():
        if json_body is None:
            raise ValueError("no body")
        return json_body

    return SimpleNamespace(is_success=False, status_code=status, json=_json)


class _Calls:
    def __init__(self, responses):
        self._responses = list(responses)
        self.requests = []

    def post(self, url, *, headers, json):
        self.requests.append({"url": url, "headers": headers, "json": json})
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _provider():
    return InstagramProvider()


# --- send_message ------------------------------------------------------------


def test_send_message_text_only(monkeypatch):
    calls = _Calls([_ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    _provider().send_message(access_token="tok", channel_identifier="PAGE_1", to="CUST", message="hi")

    assert len(calls.requests) == 1
    req = calls.requests[0]
    assert req["url"] == "https://graph.instagram.com/v21.0/PAGE_1/messages"
    assert req["headers"]["Authorization"] == "Bearer tok"
    assert req["json"] == {
        "recipient": {"id": "CUST"}, "messaging_type": "RESPONSE", "message": {"text": "hi"},
    }


def test_send_message_truncates_long_text(monkeypatch):
    calls = _Calls([_ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)
    long_text = "x" * 3000

    _provider().send_message(access_token="tok", channel_identifier="PAGE_1", to="CUST", message=long_text)

    assert len(calls.requests[0]["json"]["message"]["text"]) == 1999


def test_send_message_with_images_sends_each_then_text(monkeypatch):
    calls = _Calls([_ok(), _ok(), _ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    _provider().send_message(
        access_token="tok", channel_identifier="PAGE_1", to="CUST", message="here",
        image_urls=["http://img/1.jpg", "http://img/2.jpg"],
    )

    assert len(calls.requests) == 3
    assert calls.requests[0]["json"]["message"]["attachment"]["payload"]["url"] == "http://img/1.jpg"
    assert calls.requests[1]["json"]["message"]["attachment"]["payload"]["url"] == "http://img/2.jpg"
    assert calls.requests[2]["json"]["message"]["text"] == "here"


def test_send_message_caps_images_at_15(monkeypatch):
    calls = _Calls([_ok()] * 15 + [_ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)
    urls = [f"http://img/{i}.jpg" for i in range(20)]

    _provider().send_message(access_token="tok", channel_identifier="PAGE_1", to="CUST", message="hi", image_urls=urls)

    image_requests = [r for r in calls.requests if "attachment" in r["json"]["message"]]
    assert len(image_requests) == 15


def test_send_message_retries_then_succeeds(monkeypatch):
    calls = _Calls([_fail(status=503, json_body={"error": "boom"}), _ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    _provider().send_message(access_token="tok", channel_identifier="PAGE_1", to="CUST", message="hi")

    assert len(calls.requests) == 2  # first failed, retry succeeded


def test_send_message_exhausts_retries_raises_app_error(monkeypatch):
    calls = _Calls([_fail(status=500, json_body={})] * 3)
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    with pytest.raises(AppError) as exc:
        _provider().send_message(access_token="tok", channel_identifier="PAGE_1", to="CUST", message="hi")

    assert exc.value.code == "INSTAGRAM_SEND_FAILED"
    assert exc.value.status_code == 502
    assert len(calls.requests) == 3


def test_send_message_unguarded_json_parse_masks_app_error(monkeypatch):
    # FLAG (faithful to the source): a non-JSON error body raises a JSON-decode
    # error here instead of the intended AppError — reproduced as-is.
    calls = _Calls([_fail(status=500, json_body=None)] * 3)
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    with pytest.raises(ValueError):
        _provider().send_message(access_token="tok", channel_identifier="PAGE_1", to="CUST", message="hi")


# --- reply_to_comment ---------------------------------------------------------


def test_reply_to_comment_success(monkeypatch):
    calls = _Calls([_ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    _provider().reply_to_comment(access_token="tok", comment_id="c1", message="thanks!")

    req = calls.requests[0]
    assert req["url"] == "https://graph.instagram.com/v21.0/c1/replies"
    assert req["json"] == {"message": "thanks!"}


def test_reply_to_comment_truncates_to_950(monkeypatch):
    calls = _Calls([_ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    _provider().reply_to_comment(access_token="tok", comment_id="c1", message="x" * 2000)

    assert len(calls.requests[0]["json"]["message"]) == 950


def test_reply_to_comment_failure_json_parse_guarded(monkeypatch):
    # Unlike send_message, this one guards the error-body parse (matches the
    # source's `.catch(() => null)`) — a non-JSON body doesn't mask the AppError.
    calls = _Calls([_fail(status=500, json_body=None)] * 3)
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    with pytest.raises(AppError) as exc:
        _provider().reply_to_comment(access_token="tok", comment_id="c1", message="hi")

    assert exc.value.code == "INSTAGRAM_COMMENT_REPLY_FAILED"


# --- send_private_reply_to_comment -------------------------------------------


def test_send_private_reply_to_comment_success(monkeypatch):
    calls = _Calls([_ok()])
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    _provider().send_private_reply_to_comment(
        access_token="tok", channel_identifier="PAGE_1", comment_id="c1", message="interested?"
    )

    req = calls.requests[0]
    assert req["url"] == "https://graph.instagram.com/v21.0/PAGE_1/messages"
    assert req["json"] == {
        "recipient": {"comment_id": "c1"}, "message": {"text": "interested?"},
    }


def test_send_private_reply_to_comment_failure_raises(monkeypatch):
    calls = _Calls([_fail(status=500, json_body=None)] * 3)
    monkeypatch.setattr(ig.httpx, "post", calls.post)

    with pytest.raises(AppError) as exc:
        _provider().send_private_reply_to_comment(
            access_token="tok", channel_identifier="PAGE_1", comment_id="c1", message="hi"
        )

    assert exc.value.code == "INSTAGRAM_PRIVATE_REPLY_FAILED"
