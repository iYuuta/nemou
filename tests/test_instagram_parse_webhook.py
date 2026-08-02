"""Tests for InstagramProvider.parse_webhook (port of parseWebhook)."""

from __future__ import annotations

from app.domain.entities import ChannelType
from app.providers.channels.instagram import InstagramProvider

provider = InstagramProvider()


def _text_event(**overrides):
    event = {
        "recipient": {"id": "PAGE_1"},
        "sender": {"id": "CUST_1"},
        "message": {"mid": "mid_1", "text": "salam, 3ndkom jackets?"},
        "timestamp": 1_700_000_000_000,
    }
    event.update(overrides)
    return {"object": "instagram", "entry": [{"id": "PAGE_1", "messaging": [event]}]}


def test_basic_text_message() -> None:
    out = provider.parse_webhook(_text_event())
    assert len(out) == 1
    msg = out[0]
    assert msg.channel is ChannelType.INSTAGRAM
    assert msg.external_user_id == "CUST_1"
    assert msg.external_message_id == "mid_1"
    assert msg.channel_identifier == "PAGE_1"
    assert msg.page_id == "PAGE_1"
    assert msg.text == "salam, 3ndkom jackets?"
    assert msg.audio_url is None
    assert msg.image_url is None
    assert msg.story_reply is None
    # epoch ms -> JS-style ISO with millis + Z
    assert msg.timestamp == "2023-11-14T22:13:20.000Z"
    assert msg.raw_payload["message"]["mid"] == "mid_1"


def test_non_instagram_object_returns_empty() -> None:
    payload = _text_event()
    payload["object"] = "whatsapp_business_account"
    assert provider.parse_webhook(payload) == []


def test_loop_prevention_sender_equals_external_id() -> None:
    # sender == recipient id -> the business's own echo, dropped.
    payload = _text_event(sender={"id": "PAGE_1"})
    assert provider.parse_webhook(payload) == []


def test_audio_only_message_sets_audio_url_and_empty_text() -> None:
    payload = _text_event(
        message={
            "mid": "mid_a",
            "attachments": [{"type": "audio", "payload": {"url": "https://cdn/a.ogg"}}],
        }
    )
    out = provider.parse_webhook(payload)
    assert len(out) == 1
    assert out[0].audio_url == "https://cdn/a.ogg"
    assert out[0].text == ""
    assert out[0].image_url is None


def test_image_attachment_sets_image_url() -> None:
    payload = _text_event(
        message={
            "mid": "mid_i",
            "attachments": [{"type": "image", "payload": {"url": "https://cdn/i.jpg"}}],
        }
    )
    out = provider.parse_webhook(payload)
    assert out[0].image_url == "https://cdn/i.jpg"
    assert out[0].audio_url is None


def test_story_reply_populated() -> None:
    payload = _text_event(
        message={
            "mid": "mid_s",
            "text": "nice!",
            "reply_to": {"story": {"id": "story_9", "url": "https://cdn/s.jpg"}},
        }
    )
    out = provider.parse_webhook(payload)
    assert out[0].story_reply is not None
    assert out[0].story_reply.story_id == "story_9"
    assert out[0].story_reply.story_url == "https://cdn/s.jpg"


def test_message_with_no_content_is_skipped() -> None:
    payload = _text_event(message={"mid": "mid_x"})  # no text/audio/image
    assert provider.parse_webhook(payload) == []


def test_page_object_same_ids_not_treated_as_instagram() -> None:
    # object=="page", entryPageId == recipientId, no platform hint -> skipped.
    event = {
        "recipient": {"id": "SAME"},
        "sender": {"id": "CUST"},
        "message": {"mid": "m", "text": "hi"},
        "timestamp": 1_700_000_000_000,
    }
    payload = {"object": "page", "entry": [{"id": "SAME", "messaging": [event]}]}
    assert provider.parse_webhook(payload) == []


def test_page_object_differing_ids_treated_as_instagram() -> None:
    # entryPageId != recipientId -> detected as an Instagram event.
    event = {
        "recipient": {"id": "IG_ACCT"},
        "sender": {"id": "CUST"},
        "message": {"mid": "m", "text": "hi"},
        "timestamp": 1_700_000_000_000,
    }
    payload = {"object": "page", "entry": [{"id": "PAGE_2", "messaging": [event]}]}
    out = provider.parse_webhook(payload)
    assert len(out) == 1
    assert out[0].channel_identifier == "IG_ACCT"  # externalId = recipientId
    assert out[0].page_id == "PAGE_2"  # pageId = entryPageId


def test_page_object_with_platform_instagram_hint() -> None:
    event = {
        "platform": "instagram",
        "recipient": {"id": "SAME"},
        "sender": {"id": "CUST"},
        "message": {"mid": "m", "text": "hi"},
        "timestamp": 1_700_000_000_000,
    }
    payload = {"object": "page", "entry": [{"id": "SAME", "messaging": [event]}]}
    out = provider.parse_webhook(payload)
    assert len(out) == 1


def test_missing_timestamp_uses_now_iso() -> None:
    payload = _text_event()
    del payload["entry"][0]["messaging"][0]["timestamp"]
    out = provider.parse_webhook(payload)
    assert out[0].timestamp.endswith("Z")


def test_multiple_entries_and_events() -> None:
    e1 = {
        "recipient": {"id": "P"},
        "sender": {"id": "C1"},
        "message": {"mid": "1", "text": "a"},
        "timestamp": 1_700_000_000_000,
    }
    e2 = {
        "recipient": {"id": "P"},
        "sender": {"id": "C2"},
        "message": {"mid": "2", "text": "b"},
        "timestamp": 1_700_000_000_000,
    }
    payload = {"object": "instagram", "entry": [{"id": "P", "messaging": [e1, e2]}]}
    out = provider.parse_webhook(payload)
    assert [m.external_user_id for m in out] == ["C1", "C2"]


def test_missing_mid_yields_none_external_message_id() -> None:
    payload = _text_event(message={"text": "hi"})
    out = provider.parse_webhook(payload)
    assert out[0].external_message_id is None
