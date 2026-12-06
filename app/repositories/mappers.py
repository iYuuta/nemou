"""Row mappers — ported from repositories/supabase/mappers.ts, incrementally.

Only the conversation/message mappers (and the metadata normalization they need)
are ported for this component; the rest arrive with their repos.

Key fidelity point — `conversation.metadata` is an app-written JSON contract, so
its keys stay **camelCase** (`leadData`, `resetAt`, `offeredImageProductIds`,
`activeProducts`, `productIds`, `products`, and the product snapshot fields like
`productType`/`imageUrls`). Those are the exact keys the TS wrote and reads back;
they are NOT DB snake_case columns. Only actual table columns (client_id,
external_user_id, ...) are snake_case. The nested product snapshots are lifted
into `ActiveConversationProduct` dataclasses (snake_case fields), mirroring the
TS mapper's typed normalization.
"""

from __future__ import annotations

import math
from typing import Any

from app.domain.entities import (
    ActiveConversationProduct,
    Agent,
    BusinessType,
    ChannelType,
    Client,
    ClientChannel,
    ClientFeatures,
    ClientLeadField,
    ClientStatus,
    Conversation,
    ConversationMetadata,
    ConversationState,
    DEFAULT_CLIENT_FEATURES,
    Lead,
    Message,
    MessageDirection,
    Notification,
    Product,
)
from app.lib.token_crypto import decrypt_secret


def _is_number(value: Any) -> bool:
    # JS `typeof x === "number"` excludes booleans; Python bool is an int subclass.
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _coerce_state(value: Any) -> Any:
    # TS does a bare cast (`row.state as ...`) with no validation, so unknown DB
    # values (e.g. legacy RESOLVED/HANDOFF) pass through as-is. ConversationState
    # is a str-Enum, so keeping the raw string still compares equal to members.
    try:
        return ConversationState(value)
    except ValueError:
        return value


def _coerce_channel(value: Any) -> Any:
    try:
        return ChannelType(value)
    except ValueError:
        return value


def _coerce_business_type(value: Any) -> Any:
    if not isinstance(value, str):
        return None
    try:
        return BusinessType(value)
    except ValueError:
        return value


def _string_list(value: Any) -> list[str]:
    # `filter(item => typeof item === "string" && item.length > 0)`
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and len(item) > 0]


def map_conversation_row(row: dict[str, Any]) -> Conversation:
    return Conversation(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        client_channel_id=str(row["client_channel_id"]),
        channel=_coerce_channel(row.get("channel")),
        external_user_id=str(row["external_user_id"]),
        state=_coerce_state(row.get("state")),
        metadata=normalize_conversation_metadata(row.get("metadata")),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def map_message_row(row: dict[str, Any]) -> Message:
    metadata = row.get("metadata")
    return Message(
        id=str(row["id"]),
        conversation_id=str(row["conversation_id"]),
        client_id=str(row["client_id"]),
        channel=_coerce_channel(row.get("channel")),
        direction=MessageDirection(row["direction"]),
        external_message_id=row.get("external_message_id"),  # `?? null`
        text=str(row["text"]),
        metadata=metadata if isinstance(metadata, dict) else None,
        created_at=str(row["created_at"]),
    )


def map_product_row(row: dict[str, Any]) -> Product:
    """Port of `mapProductRow` (mappers.ts). Faithful to its `?? undefined` /
    `?? null` / `?? []` defaults and the bare cast on `status`/`product_type`."""
    price = row.get("price")
    return Product(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        name=str(row["name"]),
        # `(row.category as string | null) ?? undefined`
        category=row.get("category") if row.get("category") is not None else None,
        # `(row.product_type as BusinessType | null) ?? "OTHER"` — null -> OTHER;
        # a present (even unrecognized) value is kept via the bare-cast passthrough.
        product_type=_business_type_or_other(row.get("product_type")),
        # `(row.search_keywords as string | null) ?? null`
        search_keywords=row.get("search_keywords"),
        description=row.get("description") if row.get("description") is not None else None,
        # `row.price != null ? Number(row.price) : undefined`
        price=float(price) if price is not None else None,
        # `(row.status ...) ?? undefined` — bare cast, kept as-is.
        status=row.get("status") if row.get("status") is not None else None,
        # `(row.image_urls as string[] | null) ?? []`
        image_urls=row.get("image_urls") if row.get("image_urls") is not None else [],
        metadata=row.get("metadata") if row.get("metadata") is not None else None,
        # `row.created_at ? String(row.created_at) : undefined` (falsy -> None)
        created_at=str(row["created_at"]) if row.get("created_at") else None,
        updated_at=str(row["updated_at"]) if row.get("updated_at") else None,
    )


def _business_type_or_other(value: Any) -> BusinessType | str:
    """`(row.<type> as BusinessType | null) ?? "OTHER"` — null -> OTHER; a present
    (even unrecognized) value is kept via the bare-cast passthrough."""
    if value is None:
        return BusinessType.OTHER
    try:
        return BusinessType(value)
    except ValueError:
        return value


def _coerce_client_status(value: Any) -> Any:
    # TS bare cast (`row.status as Client["status"]`); tolerantly coerce, keep raw.
    try:
        return ClientStatus(value)
    except ValueError:
        return value


def _optional_str(value: Any) -> str | None:
    """Nullable text column -> stripped str, with blank treated as unset."""
    return value.strip() or None if isinstance(value, str) else None


def map_client_row(row: dict[str, Any]) -> Client:
    """Port of `mapClientRow`. `instagram_external_id`/`instagram_page_id` are
    hard-nulled by the source; features go through `normalize_client_features`."""
    config = row.get("config")
    notifier_config = row.get("notifier_config")
    lead_sink_config = row.get("lead_sink_config")
    return Client(
        id=str(row["id"]),
        business_name=str(row["business_name"]),
        business_type=_business_type_or_other(row.get("business_type")),
        config=config if isinstance(config, dict) else {},
        # Tolerate the columns being absent entirely: a DB that hasn't had the
        # notifier/lead-sink migration applied yet still maps cleanly (no
        # notifier configured), rather than KeyError-ing the whole webhook.
        notifier_type=_optional_str(row.get("notifier_type")),
        notifier_config=notifier_config if isinstance(notifier_config, dict) else {},
        lead_sink_type=_optional_str(row.get("lead_sink_type")),
        lead_sink_config=lead_sink_config if isinstance(lead_sink_config, dict) else {},
        features=normalize_client_features(row.get("features")),
        status=_coerce_client_status(row.get("status")),
        instagram_external_id=None,
        instagram_page_id=None,
        human_handoff_method=str(row["human_handoff_method"]),
        owner_id=str(row["owner_id"]),
        owner_email=str(row["owner_email"]),
        owner_phone=str(row["owner_phone"]),
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]) if row.get("updated_at") else None,
    )


def normalize_client_features(value: Any) -> ClientFeatures:
    """Port of `normalizeClientFeatures`: per-flag boolean-or-default; the limit
    is kept only when a finite positive number (floored), else None."""
    raw = value if isinstance(value, dict) else {}

    def _bool(key: str, fallback: bool) -> bool:
        return raw[key] if isinstance(raw.get(key), bool) else fallback

    limit = raw.get("monthly_message_limit")
    monthly_limit = (
        int(math.floor(limit))
        if isinstance(limit, (int, float))
        and not isinstance(limit, bool)
        and math.isfinite(limit)
        and limit > 0
        else None
    )
    return ClientFeatures(
        bot_enabled=_bool("bot_enabled", DEFAULT_CLIENT_FEATURES.bot_enabled),
        voice_enabled=_bool("voice_enabled", DEFAULT_CLIENT_FEATURES.voice_enabled),
        comment_replies_enabled=_bool(
            "comment_replies_enabled", DEFAULT_CLIENT_FEATURES.comment_replies_enabled
        ),
        story_reply_enabled=_bool(
            "story_reply_enabled", DEFAULT_CLIENT_FEATURES.story_reply_enabled
        ),
        monthly_message_limit=monthly_limit,
    )


def map_agent_row(row: dict[str, Any]) -> Agent:
    return Agent(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        name=str(row["name"]),
        model=str(row["model"]),
        temperature=float(row["temperature"]),
        max_tokens=int(row["max_tokens"]),
        enabled=bool(row["enabled"]),
        created_at=str(row["created_at"]),
    )


def map_lead_row(row: dict[str, Any]) -> Lead:
    lead_data = row.get("lead_data")
    return Lead(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        conversation_id=str(row["conversation_id"]),
        lead_type=row.get("lead_type") if row.get("lead_type") is not None else "LEAD",
        lead_data=lead_data if isinstance(lead_data, dict) else {},
        status=row.get("status") if row.get("status") is not None else "NEW",
        created_at=str(row["created_at"]),
        # updated_at is a recent column; fall back to created_at for older rows.
        updated_at=str(row.get("updated_at") if row.get("updated_at") is not None else row["created_at"]),
    )


def map_client_lead_field_row(row: dict[str, Any]) -> ClientLeadField:
    return ClientLeadField(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        field_key=str(row["field_key"]),
        label=str(row["label"]),
        field_type=row["field_type"],  # bare cast
        is_required=bool(row["is_required"]),
        sort_order=int(row["sort_order"]),
        created_at=str(row["created_at"]),
    )


def map_client_channel_row(row: dict[str, Any]) -> ClientChannel:
    """Port of `mapClientChannelRow` — note the access token is DECRYPTED here."""
    return ClientChannel(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        channel_type=_coerce_channel(row.get("channel_type")),
        external_id=str(row["external_id"]),
        page_id=str(row["page_id"]) if row.get("page_id") else None,
        access_token=decrypt_secret(str(row["access_token"])),
        token_expires_at=str(row["token_expires_at"]) if row.get("token_expires_at") else None,
        status=row.get("status"),  # bare cast
        created_at=str(row["created_at"]),
        updated_at=str(row["updated_at"]),
    )


def map_notification_row(row: dict[str, Any]) -> Notification:
    return Notification(
        id=str(row["id"]),
        client_id=str(row["client_id"]),
        lead_id=row.get("lead_id") if row.get("lead_id") is not None else None,
        type=row.get("type"),  # bare cast
        subject=str(row["subject"]),
        body=str(row["body"]),
        delivered_at=row.get("delivered_at") if row.get("delivered_at") is not None else None,
        created_at=str(row["created_at"]),
    )


def normalize_conversation_metadata(value: Any) -> ConversationMetadata:
    metadata: dict[str, Any] = value if isinstance(value, dict) else {}
    active_products = normalize_active_products(metadata.get("activeProducts"))

    # Spread the original, then override the two normalized keys (mirrors the TS
    # `{ ...metadata, offeredImageProductIds, activeProducts }`). `None` here is
    # the faithful stand-in for TS `undefined`: every downstream read is
    # `.get(key) or []` / `?? []`, so absent and None behave identically.
    raw_offered = metadata.get("offeredImageProductIds")
    return {
        **metadata,
        "offeredImageProductIds": (
            _string_list(raw_offered) if isinstance(raw_offered, list) else None
        ),
        "activeProducts": active_products,
    }


def normalize_active_products(value: Any) -> dict[str, Any] | None:
    if not isinstance(value, dict):
        return None
    products = []
    for raw_product in value.get("products") or []:
        normalized = normalize_active_conversation_product(raw_product)
        if normalized is not None:
            products.append(normalized)
    return {"productIds": _string_list(value.get("productIds")), "products": products}


def normalize_active_conversation_product(value: Any) -> ActiveConversationProduct | None:
    if not isinstance(value, dict):
        return None
    id_ = value.get("id") if isinstance(value.get("id"), str) else ""
    name = value.get("name") if isinstance(value.get("name"), str) else ""
    if not id_ or not name:
        return None

    metadata = value.get("metadata")
    image_urls = value.get("imageUrls")
    return ActiveConversationProduct(
        id=id_,
        name=name,
        price=value.get("price") if _is_number(value.get("price")) else None,
        category=value.get("category") if isinstance(value.get("category"), str) else None,
        product_type=_coerce_business_type(value.get("productType")),
        description=value.get("description") if isinstance(value.get("description"), str) else None,
        metadata=metadata if isinstance(metadata, dict) else {},
        image_urls=_string_list(image_urls) if isinstance(image_urls, list) else None,
    )
