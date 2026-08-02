"""Domain entities — ported from domain/entities.ts, incrementally.

Only the entities the currently-ported components touch are defined here; the
rest arrive with their components. TS interfaces use camelCase; the Python port
uses snake_case throughout (idiomatic, and the whole service will be snake_case).
These are plain dataclasses with no behavior, matching the TS "types only" rule.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ChannelType(str, Enum):
    INSTAGRAM = "INSTAGRAM"
    MESSENGER = "MESSENGER"
    WEBSITE = "WEBSITE"


class BusinessType(str, Enum):
    """Port of the `business_type` enum (schema.sql) / `businessTypeSchema`."""

    CAR_RENTAL = "CAR_RENTAL"
    CAR_SALES = "CAR_SALES"
    AUTO_REPAIR = "AUTO_REPAIR"
    CLOTHING = "CLOTHING"
    ECOMMERCE = "ECOMMERCE"
    RETAIL = "RETAIL"
    RESTAURANT = "RESTAURANT"
    CAFE = "CAFE"
    BAKERY = "BAKERY"
    HOTEL = "HOTEL"
    TRAVEL_AGENCY = "TRAVEL_AGENCY"
    REAL_ESTATE = "REAL_ESTATE"
    DENTAL_CLINIC = "DENTAL_CLINIC"
    MEDICAL_CLINIC = "MEDICAL_CLINIC"
    PHARMACY = "PHARMACY"
    SALON = "SALON"
    SPA = "SPA"
    FITNESS_GYM = "FITNESS_GYM"
    LAW_FIRM = "LAW_FIRM"
    ACCOUNTING = "ACCOUNTING"
    INSURANCE = "INSURANCE"
    SCHOOL = "SCHOOL"
    TRAINING_CENTER = "TRAINING_CENTER"
    HOME_SERVICES = "HOME_SERVICES"
    APPOINTMENT_BASED = "APPOINTMENT_BASED"
    OTHER = "OTHER"


class MessageDirection(str, Enum):
    INBOUND = "INBOUND"
    OUTBOUND = "OUTBOUND"


class ConversationState(str, Enum):
    """Port of the TS `ConversationState` enum (domain/entities.ts).

    NOTE: the DB `conversation_state` enum (schema.sql) additionally lists
    `RESOLVED` and `HANDOFF`, which the application code never uses — this mirror
    of the *code* enum is intentional and matches the source's own mismatch.
    """

    NEW = "NEW"
    ACTIVE = "ACTIVE"
    BROWSING = "BROWSING"
    QUALIFYING = "QUALIFYING"
    COLLECTING_INFORMATION = "COLLECTING_INFORMATION"
    READY_FOR_HANDOFF = "READY_FOR_HANDOFF"
    HANDED_OFF = "HANDED_OFF"
    CLOSED = "CLOSED"


@dataclass
class StoryReply:
    """`{ storyId, storyUrl }` — present when a DM replies to a business story."""

    story_id: str | None
    story_url: str | None


@dataclass
class IncomingMessage:
    """Port of the `IncomingMessage` interface (domain/entities.ts)."""

    channel: ChannelType
    external_user_id: str
    external_message_id: str | None
    channel_identifier: str
    text: str
    timestamp: str
    raw_payload: Any
    page_id: str | None = None
    audio_url: str | None = None
    image_url: str | None = None
    story_reply: StoryReply | None = None


@dataclass
class IncomingComment:
    """Port of the `IncomingComment` interface (domain/entities.ts).

    A public comment on a business post. Kept distinct from IncomingMessage:
    comments are public, have no conversation, and are answered via the
    comment-reply APIs. `from_user_id` is intentionally NOT filtered here — the
    business's own comments are dropped later in `process_incoming_comment`
    (loop prevention), not in the parser, matching the TS split.
    """

    channel: ChannelType
    comment_id: str
    channel_identifier: str
    media_id: str | None
    parent_comment_id: str | None
    from_user_id: str
    from_username: str | None
    text: str
    timestamp: str
    raw_payload: Any = field(default=None)


# `LeadData` and `ConversationMetadata` are open dict shapes in the TS
# (`Record<string, unknown>` and an interface with an index signature). Keeping
# them as plain dicts is the faithful representation — the pipeline reads
# arbitrary keys (leadData, resetAt, offeredImageProductIds, activeProducts, ...)
# straight off the JSONB, and a dataclass would drop unknown passthrough keys.
LeadData = dict[str, Any]
ConversationMetadata = dict[str, Any]


# TS: `type ClientLeadFieldType = "text" | "number" | "boolean" | "date"`.
# Kept as a plain string in the port — no code branches on it (it's carried
# through to the model/persistence), so a Literal/Enum would add validation the
# source never performs.
ClientLeadFieldType = str


@dataclass
class ClientLeadField:
    """Port of the `ClientLeadField` type (domain/entities.ts).

    One configurable field a client wants collected from leads (e.g. name,
    phone, product). Drives the lead-qualification FSM and the product-field
    heuristic (`find_likely_product_lead_field`)."""

    id: str
    client_id: str
    field_key: str
    label: str
    field_type: ClientLeadFieldType
    is_required: bool
    sort_order: int
    created_at: str


@dataclass
class ActiveConversationProduct:
    """Port of the `ActiveConversationProduct` interface — a product snapshot
    carried in `conversation.metadata.activeProducts.products`."""

    id: str
    name: str
    price: float | None
    category: str | None
    product_type: BusinessType | None
    description: str | None
    metadata: dict[str, Any]
    image_urls: list[str] | None = None


# TS: `status?: "AVAILABLE" | "RESERVED" | "SOLD" | "OUT_OF_STOCK"`. Kept as a
# plain string (the mapper does a bare cast, no validation).
ProductStatus = str


@dataclass
class Product:
    """Port of the `Product` interface (domain/entities.ts).

    `product_type` is typed `BusinessType | str`: `map_product_row` keeps an
    unrecognized DB value as the raw string (the TS does a bare cast), so the
    port must tolerate one too."""

    id: str
    name: str
    product_type: BusinessType | str
    client_id: str | None = None
    category: str | None = None
    search_keywords: str | None = None
    description: str | None = None
    price: float | None = None
    status: ProductStatus | None = None
    image_urls: list[str] = field(default_factory=list)
    metadata: dict[str, Any] | None = None
    created_at: str | None = None
    updated_at: str | None = None


@dataclass
class Conversation:
    """Port of the `Conversation` interface (domain/entities.ts)."""

    id: str
    client_id: str
    client_channel_id: str
    channel: ChannelType
    external_user_id: str
    state: ConversationState
    metadata: ConversationMetadata
    created_at: str
    updated_at: str
    page_id: str | None = None


@dataclass
class Message:
    """Port of the `Message` interface (domain/entities.ts)."""

    id: str
    conversation_id: str
    client_id: str
    channel: ChannelType
    direction: MessageDirection
    text: str
    created_at: str
    external_message_id: str | None = None
    metadata: dict[str, Any] | None = None


class ClientStatus(str, Enum):
    ENABLED = "ENABLED"
    DISABLED = "DISABLED"


@dataclass
class ClientFeatures:
    """Port of `ClientFeatures` (domain/entities.ts)."""

    bot_enabled: bool
    voice_enabled: bool
    comment_replies_enabled: bool
    story_reply_enabled: bool
    monthly_message_limit: int | None


@dataclass
class Client:
    """Port of the `Client` interface (domain/entities.ts).

    Only the fields the webhook pipeline reads are typed strictly; `config` and
    `channels` are kept loose (the full client CRUD lives in the dashboard-side
    client repo, out of bot-logic scope)."""

    id: str
    business_name: str
    business_type: BusinessType
    features: ClientFeatures
    status: ClientStatus
    human_handoff_method: str
    owner_id: str
    owner_email: str
    owner_phone: str
    instagram_external_id: str | None = None
    instagram_page_id: str | None = None
    config: dict[str, Any] | None = None
    channels: Any = None
    # Per-client integration routing. `*_type` names the provider
    # (`get_notifier`/`get_lead_sink` resolve it); `*_config` holds only that
    # provider's routing params (chat_id, spreadsheet_id) — never secrets,
    # which stay in app-level Settings. Both default to unset: no notifier and
    # no external lead sink.
    notifier_type: str | None = None
    notifier_config: dict[str, Any] = field(default_factory=dict)
    lead_sink_type: str | None = None
    lead_sink_config: dict[str, Any] = field(default_factory=dict)
    created_at: str | None = None
    updated_at: str | None = None


# Default feature flags (`DEFAULT_CLIENT_FEATURES` in entities.ts) — the
# per-flag fallback `normalize_client_features` uses when a flag is absent/wrong
# type, so adding a new flag never needs a data backfill.
DEFAULT_CLIENT_FEATURES = ClientFeatures(
    bot_enabled=True,
    voice_enabled=True,
    comment_replies_enabled=True,
    story_reply_enabled=False,
    monthly_message_limit=None,
)


@dataclass
class Agent:
    """Port of the `Agent` interface. Loaded by the webhook for its side effect
    and otherwise unused, so fields are typed loosely-faithfully."""

    id: str
    client_id: str
    name: str
    model: str
    temperature: float
    max_tokens: int
    enabled: bool
    created_at: str


# TS: `type LeadStatus = "NEW" | "CONTACTED" | "CONFIRMED" | "PAID" | "LOST"`.
LeadStatus = str


@dataclass
class Lead:
    """Port of the `Lead` interface (domain/entities.ts)."""

    id: str
    client_id: str
    conversation_id: str
    lead_type: str  # "LEAD" | "BOOKING"
    lead_data: dict[str, Any]
    status: LeadStatus
    created_at: str
    updated_at: str


# TS: `type ClientChannelStatus = "ACTIVE" | "DISCONNECTED"`.
ClientChannelStatus = str


@dataclass
class ClientChannel:
    """Port of the `ClientChannel` interface (domain/entities.ts).

    `access_token` is stored encrypted at rest and DECRYPTED by
    `map_client_channel_row`, so this holds the plaintext token ready for
    outbound API calls."""

    id: str
    client_id: str
    channel_type: ChannelType
    external_id: str
    access_token: str
    status: ClientChannelStatus
    created_at: str
    updated_at: str
    page_id: str | None = None
    token_expires_at: str | None = None


@dataclass
class NormalizedIncomingMessage:
    """Port of `NormalizedIncomingMessage` (domain/entities.ts)."""

    client_id: str
    channel_id: str
    channel_type: ChannelType
    external_user_id: str
    external_message_id: str | None
    text: str
    timestamp: str
    raw_payload: Any
    page_id: str | None = None
    story_reply: StoryReply | None = None


@dataclass
class ResolvedChannel:
    """Return shape of `channelResolutionService.resolveIncomingChannel`.

    The channel-resolution service is a separate (not-yet-ported) dependency;
    this captures the fields the webhook pipeline reads off its result."""

    client_id: str
    channel_id: str
    channel_type: ChannelType
    access_token: str
    external_id: str
    page_id: str | None = None


@dataclass
class AIResponse:
    """Port of the `AIResponse` interface (domain/entities.ts).

    `content` and its `parts` are kept as plain dicts — the app's conversation-
    content contract, matching the camelCase part shapes the tool loop appends
    and re-sends (`{text, thoughtSignature?}` / `{functionCall:{name,args},
    thoughtSignature?}`). The Gemini provider translates to/from the SDK's own
    (snake_case) part shape at its boundary."""

    text: str
    function_calls: list[dict[str, Any]]  # [{"name": str, "args": dict, "id": str | None}]
    content: dict[str, Any]  # {"role": "model", "parts": [...]}


# Notification delivery-channel label written to `notifications.type`. Code
# only ever writes "DASHBOARD" now (the audit row every notification gets);
# the DB enum still carries retired "EMAIL"/"PUSHOVER" labels for historical
# rows, which nothing writes anymore.
NotificationType = str


@dataclass
class Notification:
    """Port of the `Notification` interface (domain/entities.ts)."""

    id: str
    client_id: str
    type: NotificationType
    subject: str
    body: str
    created_at: str
    lead_id: str | None = None
    delivered_at: str | None = None
