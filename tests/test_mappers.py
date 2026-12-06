"""Tests for app.repositories.mappers (pure functions — no DB)."""

from __future__ import annotations

from app.domain.entities import ChannelType, ConversationState, MessageDirection
from app.repositories.mappers import (
    map_conversation_row,
    map_message_row,
    normalize_conversation_metadata,
)


def _conv_row(**overrides):
    row = {
        "id": "conv_1",
        "client_id": "client_1",
        "client_channel_id": "chan_1",
        "channel": "INSTAGRAM",
        "external_user_id": "CUST_1",
        "state": "NEW",
        "metadata": {},
        "created_at": "2024-06-01T00:00:00+00:00",
        "updated_at": "2024-06-01T01:00:00+00:00",
    }
    row.update(overrides)
    return row


def test_map_conversation_row_basic() -> None:
    conv = map_conversation_row(_conv_row())
    assert conv.id == "conv_1"
    assert conv.channel is ChannelType.INSTAGRAM
    assert conv.state is ConversationState.NEW
    assert conv.metadata["activeProducts"] is None
    assert conv.metadata["offeredImageProductIds"] is None


def test_map_conversation_row_unknown_state_passes_through() -> None:
    # DB enum has RESOLVED/HANDOFF that the code enum lacks; the TS cast keeps
    # them as-is rather than raising, so the port must too.
    conv = map_conversation_row(_conv_row(state="RESOLVED"))
    assert conv.state == "RESOLVED"  # raw string preserved


def test_map_message_row_with_and_without_metadata() -> None:
    base = {
        "id": "m1",
        "conversation_id": "conv_1",
        "client_id": "client_1",
        "channel": "INSTAGRAM",
        "direction": "INBOUND",
        "text": "hi",
        "created_at": "2024-06-01T00:00:00+00:00",
    }
    m = map_message_row({**base, "metadata": {"raw": {"x": 1}}, "external_message_id": "mid1"})
    assert m.direction is MessageDirection.INBOUND
    assert m.metadata == {"raw": {"x": 1}}
    assert m.external_message_id == "mid1"

    m2 = map_message_row({**base, "metadata": None})
    assert m2.metadata is None
    assert m2.external_message_id is None  # missing -> None


def test_normalize_metadata_preserves_passthrough_camelcase_keys() -> None:
    meta = normalize_conversation_metadata(
        {
            "leadData": {"phone": "0600"},
            "resetAt": "2024-06-01T00:00:00Z",
            "offeredImageProductIds": ["p1", "", 5, "p2"],
        }
    )
    assert meta["leadData"] == {"phone": "0600"}
    assert meta["resetAt"] == "2024-06-01T00:00:00Z"
    # non-strings / empty filtered out
    assert meta["offeredImageProductIds"] == ["p1", "p2"]


def test_normalize_metadata_active_products() -> None:
    meta = normalize_conversation_metadata(
        {
            "activeProducts": {
                "productIds": ["p1", "", "p2"],
                "products": [
                    {
                        "id": "p1",
                        "name": "Veste",
                        "price": 300,
                        "category": "jackets",
                        "productType": "CLOTHING",
                        "description": "warm",
                        "metadata": {"size": "M"},
                        "imageUrls": ["https://a.jpg", 3, ""],
                    },
                    {"id": "p2"},  # missing name -> dropped
                    {"name": "no id"},  # missing id -> dropped
                ],
            }
        }
    )
    ap = meta["activeProducts"]
    assert ap["productIds"] == ["p1", "p2"]
    assert len(ap["products"]) == 1
    prod = ap["products"][0]
    assert prod.id == "p1"
    assert prod.name == "Veste"
    assert prod.price == 300
    assert prod.product_type.value == "CLOTHING"
    assert prod.image_urls == ["https://a.jpg"]


def test_normalize_metadata_non_dict_input() -> None:
    meta = normalize_conversation_metadata(None)
    assert meta["activeProducts"] is None
    assert meta["offeredImageProductIds"] is None


def test_normalize_metadata_price_bool_rejected() -> None:
    meta = normalize_conversation_metadata(
        {"activeProducts": {"products": [{"id": "p", "name": "n", "price": True}]}}
    )
    # JS `typeof true === "boolean"` (not number) -> price null
    assert meta["activeProducts"]["products"][0].price is None
