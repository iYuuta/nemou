"""Tests for the per-client notification layer: TelegramNotifier, the
`get_notifier` resolver, and OwnerNotificationService's log-then-send +
failure-isolation behaviour."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

import app.lib.retry as retry_mod
import app.providers.notifications.telegram_notifier as telegram_mod
from app.domain.entities import (
    BusinessType,
    Client,
    ClientFeatures,
    ClientStatus,
)
from app.errors import AppError
from app.providers.notifications.base import NotifierBase, NullNotifier
from app.providers.notifications.factory import get_notifier
from app.providers.notifications.owner_notification_service import (
    OwnerNotificationService,
)
from app.providers.notifications.telegram_notifier import TelegramNotifier


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(retry_mod.time, "sleep", lambda _s: None)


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
    base = dict(telegram_bot_token="bot-token", google_service_account_json=None)
    base.update(overrides)
    return SimpleNamespace(**base)


class FakeNotificationRepo:
    def __init__(self, *, raises=None):
        self.created = []
        self.raises = raises

    def create(self, **kwargs):
        if self.raises:
            raise self.raises
        self.created.append(kwargs)
        return SimpleNamespace(id="n1")


# --- TelegramNotifier ---------------------------------------------------------


def test_telegram_sends_to_the_clients_chat_id(monkeypatch):
    calls = []

    def fake_post(url, *, json):
        calls.append({"url": url, "json": json})
        return SimpleNamespace(is_success=True)

    monkeypatch.setattr(telegram_mod.httpx, "post", fake_post)
    notifier = TelegramNotifier(chat_id="12345", settings=_settings())

    notifier.send("New lead\n\ndetails")

    assert len(calls) == 1
    assert calls[0]["url"] == "https://api.telegram.org/botbot-token/sendMessage"
    assert calls[0]["json"]["chat_id"] == "12345"
    assert calls[0]["json"]["text"] == "New lead\n\ndetails"


# A TelegramNotifier exists only because the client's notifier_type named it,
# so incomplete config is a misconfiguration and must be LOUD — a silent no-op
# means the owner stops getting lead alerts with nothing in the logs. The
# genuinely-silent path is NullNotifier (notifier_type unset), covered below.


def test_telegram_raises_loudly_without_a_chat_id(monkeypatch):
    calls = []
    monkeypatch.setattr(telegram_mod.httpx, "post", lambda *a, **k: calls.append(1))

    with pytest.raises(AppError) as exc:
        TelegramNotifier(chat_id=None, settings=_settings()).send("s")

    assert exc.value.code == "TELEGRAM_CHAT_ID_MISSING"
    assert calls == []  # never attempted the send


def test_telegram_raises_loudly_without_the_platform_token(monkeypatch):
    calls = []
    monkeypatch.setattr(telegram_mod.httpx, "post", lambda *a, **k: calls.append(1))

    with pytest.raises(AppError) as exc:
        TelegramNotifier(chat_id="123", settings=_settings(telegram_bot_token=None)).send("s")

    assert exc.value.code == "TELEGRAM_TOKEN_MISSING"
    assert calls == []


def test_misconfigured_telegram_is_logged_but_never_breaks_the_pipeline(monkeypatch):
    """The loudness must stay isolated: OwnerNotificationService swallows it into
    a logged error, so a bad notifier config can never abort a customer turn."""
    monkeypatch.setattr(telegram_mod.httpx, "post", lambda *a, **k: None)
    repo = SimpleNamespace(created=[], create=lambda **kw: repo.created.append(kw))
    service = OwnerNotificationService(
        repo, notifier_factory=lambda _c: TelegramNotifier(chat_id=None, settings=_settings())
    )

    service.notify_owner(client=_client(), subject="New lead", body="b")  # must not raise

    assert len(repo.created) == 1  # dashboard audit row still written


def test_telegram_send_failure_raises_after_retries(monkeypatch):
    monkeypatch.setattr(
        telegram_mod.httpx, "post", lambda *a, **k: SimpleNamespace(is_success=False)
    )
    notifier = TelegramNotifier(chat_id="123", settings=_settings())

    with pytest.raises(AppError) as exc:
        notifier.send("s")
    assert exc.value.code == "TELEGRAM_NOTIFY_FAILED"


def test_telegram_ignores_unknown_kwargs(monkeypatch):
    monkeypatch.setattr(
        telegram_mod.httpx, "post", lambda *a, **k: SimpleNamespace(is_success=True)
    )
    # Extra context a richer channel might use must not break a simpler one.
    TelegramNotifier(chat_id="123", settings=_settings()).send(
        "s", subject="New lead", lead_id="lead-1"
    )


# --- get_notifier -------------------------------------------------------------


def test_get_notifier_builds_telegram_from_the_client_row():
    client = _client(notifier_type="TELEGRAM", notifier_config={"chat_id": "999"})

    notifier = get_notifier(client)

    assert isinstance(notifier, TelegramNotifier)
    assert notifier._chat_id == "999"


def test_get_notifier_accepts_a_numeric_chat_id():
    # JSONB round-trips an unquoted chat id as a number.
    client = _client(notifier_type="TELEGRAM", notifier_config={"chat_id": 999})

    assert get_notifier(client)._chat_id == "999"


def test_get_notifier_is_case_insensitive():
    client = _client(notifier_type="telegram", notifier_config={"chat_id": "1"})

    assert isinstance(get_notifier(client), TelegramNotifier)


def test_get_notifier_falls_back_to_null_when_unset():
    assert isinstance(get_notifier(_client()), NullNotifier)


def test_get_notifier_falls_back_to_null_on_unknown_type():
    # A typo'd/retired type must not break that client's pipeline.
    client = _client(notifier_type="CARRIER_PIGEON", notifier_config={})

    assert isinstance(get_notifier(client), NullNotifier)


def test_null_notifier_send_is_a_noop():
    assert NullNotifier().send("anything", subject="s") is None


# --- OwnerNotificationService -------------------------------------------------


class FakeNotifier(NotifierBase):
    def __init__(self, *, raises=None):
        self.raises = raises
        self.calls = []

    def send(self, message, **kwargs):
        self.calls.append({"message": message, **kwargs})
        if self.raises:
            raise self.raises


def test_notify_owner_logs_then_sends_via_the_clients_notifier():
    repo = FakeNotificationRepo()
    notifier = FakeNotifier()
    service = OwnerNotificationService(repo, notifier_factory=lambda _c: notifier)

    service.notify_owner(
        client=_client(), subject="New lead", body="details", lead_id="lead-1"
    )

    assert repo.created == [
        {
            "client_id": "client-1",
            "lead_id": "lead-1",
            "type": "DASHBOARD",
            "subject": "New lead",
            "body": "details",
        }
    ]
    assert notifier.calls[0]["message"] == "New lead\n\ndetails"
    assert notifier.calls[0]["lead_id"] == "lead-1"


def test_notify_owner_isolates_a_notifier_failure():
    repo = FakeNotificationRepo()
    service = OwnerNotificationService(
        repo, notifier_factory=lambda _c: FakeNotifier(raises=RuntimeError("boom"))
    )

    # Must not raise: a notification failure mid-pipeline would abort the
    # webhook after the customer was already told their order is confirmed.
    service.notify_owner(client=_client(), subject="s", body="b")

    assert repo.created != []


def test_notify_owner_still_sends_when_the_audit_log_fails():
    repo = FakeNotificationRepo(raises=RuntimeError("db down"))
    notifier = FakeNotifier()
    service = OwnerNotificationService(repo, notifier_factory=lambda _c: notifier)

    service.notify_owner(client=_client(), subject="s", body="b")

    assert len(notifier.calls) == 1


def test_notify_owner_isolates_a_factory_failure():
    def _boom(_client):
        raise RuntimeError("bad config")

    repo = FakeNotificationRepo()
    service = OwnerNotificationService(repo, notifier_factory=_boom)

    service.notify_owner(client=_client(), subject="s", body="b")

    assert repo.created != []
