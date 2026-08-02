"""Tests for InstagramProvider.parse_comment_webhook (port of parseCommentWebhook)."""

from __future__ import annotations

from app.domain.entities import ChannelType
from app.providers.channels.instagram import InstagramProvider

provider = InstagramProvider()


def _comment_payload(**value_overrides):
    value = {
        "id": "comment_1",
        "text": "b4it n3ref taman",
        "from": {"id": "CUST_1", "username": "some_user"},
        "media": {"id": "media_9"},
        "parent_id": None,
    }
    value.update(value_overrides)
    return {
        "object": "instagram",
        "entry": [
            {"id": "BIZ_1", "time": 1_700_000_000, "changes": [{"field": "comments", "value": value}]}
        ],
    }


def test_basic_comment() -> None:
    out = provider.parse_comment_webhook(_comment_payload())
    assert len(out) == 1
    c = out[0]
    assert c.channel is ChannelType.INSTAGRAM
    assert c.comment_id == "comment_1"
    assert c.channel_identifier == "BIZ_1"
    assert c.media_id == "media_9"
    assert c.parent_comment_id is None
    assert c.from_user_id == "CUST_1"
    assert c.from_username == "some_user"
    assert c.text == "b4it n3ref taman"
    # entry.time is epoch SECONDS -> *1000 -> ms ISO
    assert c.timestamp == "2023-11-14T22:13:20.000Z"


def test_page_object_yields_no_comments() -> None:
    # Comments require object == "instagram" (unlike DMs, which also allow "page").
    payload = _comment_payload()
    payload["object"] = "page"
    assert provider.parse_comment_webhook(payload) == []


def test_non_comment_field_skipped() -> None:
    payload = _comment_payload()
    payload["entry"][0]["changes"][0]["field"] = "mentions"
    assert provider.parse_comment_webhook(payload) == []


def test_missing_text_skipped() -> None:
    assert provider.parse_comment_webhook(_comment_payload(text="")) == []


def test_whitespace_only_text_skipped() -> None:
    assert provider.parse_comment_webhook(_comment_payload(text="   ")) == []


def test_missing_comment_id_skipped() -> None:
    payload = _comment_payload()
    del payload["entry"][0]["changes"][0]["value"]["id"]
    assert provider.parse_comment_webhook(payload) == []


def test_own_comment_is_NOT_filtered_by_parser() -> None:
    # Loop prevention (from == business id) lives in process_incoming_comment,
    # NOT the parser. The parser must still return the business's own comment.
    payload = _comment_payload(**{"from": {"id": "BIZ_1", "username": "biz"}})
    out = provider.parse_comment_webhook(payload)
    assert len(out) == 1
    assert out[0].from_user_id == "BIZ_1"


def test_parent_comment_id_populated() -> None:
    out = provider.parse_comment_webhook(_comment_payload(parent_id="parent_5"))
    assert out[0].parent_comment_id == "parent_5"


def test_missing_username_and_media_default_none() -> None:
    payload = _comment_payload(**{"from": {"id": "CUST_2"}})
    del payload["entry"][0]["changes"][0]["value"]["media"]
    out = provider.parse_comment_webhook(payload)
    assert out[0].from_username is None
    assert out[0].media_id is None


def test_missing_entry_time_uses_now() -> None:
    payload = _comment_payload()
    del payload["entry"][0]["time"]
    out = provider.parse_comment_webhook(payload)
    assert out[0].timestamp.endswith("Z")


def test_entry_without_business_id_skipped() -> None:
    payload = _comment_payload()
    del payload["entry"][0]["id"]
    assert provider.parse_comment_webhook(payload) == []
