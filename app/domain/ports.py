"""Port interfaces — from domain/ports.ts, added incrementally as repos land.

Python `Protocol`s stand in for the TS interfaces. Only the ports whose
implementations exist so far are defined; the rest arrive with their components.
"""

from __future__ import annotations

from typing import Any, Protocol

from app.domain.entities import (
    AIResponse,
    ChannelType,
    Client,
    Conversation,
    ConversationState,
    IncomingComment,
    IncomingMessage,
    Message,
    MessageDirection,
    NormalizedIncomingMessage,
    Product,
    ResolvedChannel,
)


class ConversationRepository(Protocol):
    def find_or_create_by_external_user(
        self,
        *,
        client_id: str,
        client_channel_id: str,
        channel: ChannelType,
        external_user_id: str,
    ) -> Conversation: ...

    def update_state(self, conversation_id: str, state: ConversationState) -> None: ...

    def update_metadata(self, conversation_id: str, metadata: dict[str, Any]) -> None: ...

    def reset_conversation(self, conversation_id: str) -> None: ...


class MessageRepository(Protocol):
    def append(
        self,
        *,
        conversation_id: str,
        client_id: str,
        channel: ChannelType,
        direction: MessageDirection,
        text: str,
        external_message_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> Message: ...

    def list_recent(
        self, conversation_id: str, limit: int, since: str | None = None
    ) -> list[Message]: ...

    def count_inbound_since(self, client_id: str, since_iso: str) -> int: ...


class WebhookIdempotencyRepository(Protocol):
    def claim_message_id(
        self, *, message_id: str, channel_type: ChannelType, channel_identifier: str
    ) -> bool: ...

    def release_message_id(
        self, *, message_id: str, channel_type: ChannelType, channel_identifier: str
    ) -> None: ...


class AIProvider(Protocol):
    """Port of the TS `AIProvider` interface.

    NOTE on sync-vs-async: the TS is all `Promise`-returning, but this port keeps
    provider/repository calls **synchronous** (matching the supabase-py repos) —
    the async orchestration and threadpool offload live at the service layer."""

    def generate_text(
        self, *, prompt: str, max_output_tokens: int | None = None, client_id: str | None = None
    ) -> str: ...

    def transcribe_audio(
        self, *, audio_base64: str, mime_type: str, client_id: str | None = None
    ) -> str: ...

    def describe_image(
        self, *, image_base64: str, mime_type: str, client_id: str | None = None
    ) -> str: ...

    def embed_content(
        self,
        *,
        parts: list[dict[str, Any]],
        task_type: str,  # "RETRIEVAL_DOCUMENT" | "RETRIEVAL_QUERY"
        client_id: str | None = None,
    ) -> list[float]: ...

    def generate_response_with_tools(
        self,
        *,
        system_prompt: str,
        conversation_contents: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        client_id: str | None = None,
        force_text_reply: bool = False,
    ) -> AIResponse: ...

    def generate_image_product_reply(
        self,
        *,
        system_prompt: str,
        conversation_contents: list[dict[str, Any]],
        images: list[dict[str, str]],
        candidates: list[dict[str, Any]],
        client_id: str | None = None,
    ) -> str:
        """NEW (not in the ported TS source): given every customer photo from
        one debounced batch (each a `{"image_base64": ..., "mime_type": ...}`
        dict) and the catalog candidates a vector search already retrieved for
        them (merged/deduped across all images), produce the actual reply text
        in one shot — replaces the old describe-image-as-keywords-then-text-
        search interceptor."""
        ...


class ProductProvider(Protocol):
    def search_products(
        self,
        *,
        client_id: str,
        query: str | None = None,
        status: str | None = None,
        limit: int | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> list[Product]: ...

    def search_products_by_embedding(
        self,
        *,
        client_id: str,
        embedding: list[float],
        limit: int | None = None,
        attributes: dict[str, Any] | None = None,
    ) -> list[Product]: ...

    def search_products_by_image(
        self,
        *,
        client_id: str,
        image_base64: str,
        mime_type: str,
        caption: str | None = None,
        limit: int | None = None,
    ) -> list[Product]: ...

    def list_categories(self, client_id: str) -> list[str]: ...


class ProductRepository(Protocol):
    """Bot-facing slice: only the read methods the webhook/tool loop calls.

    The source `ProductRepository` also has `list_recent_available` (defined but
    never called by the bot) and full CRUD (`create`/`list`/`find_by_id`/
    `update`/`delete`, used by the dashboard product API) — deliberately NOT
    ported here (out of bot-logic scope)."""

    def list_available_names(self, client_id: str) -> list[dict[str, str]]: ...

    def list_available_by_ids(
        self, client_id: str, ids: list[str]
    ) -> list[Product]: ...


# --- WebhookService dependency ports (bot-facing slices) ---------------------
# These mirror the injected dependencies of WebhookService. Each is scoped to
# the method(s) the webhook pipeline actually calls; the concrete
# implementations (client/agent/lead/notification repos, channel-resolution)
# are separate components — the webhook is pure orchestration over these.


class ClientRepository(Protocol):
    def find_by_id(self, client_id: str) -> Client | None: ...


class AgentRepository(Protocol):
    # The webhook awaits this for its side effect and ignores the return value.
    def find_active_by_client_id(self, client_id: str) -> Any: ...


class ClientLeadFieldRepository(Protocol):
    def list_by_client_id(self, client_id: str) -> list[Any]: ...


class LeadRepository(Protocol):
    # Returns a Lead (full entity lands with the lead repo); the webhook reads
    # only `.id`.
    def create_lead(
        self, *, client_id: str, conversation_id: str, data: dict[str, Any]
    ) -> Any: ...


class NotificationProvider(Protocol):
    def notify_owner(
        self, *, client: Client, subject: str, body: str, lead_id: str | None = None
    ) -> None: ...


class NotificationRepository(Protocol):
    def create(
        self, *, client_id: str, lead_id: str | None, type: str, subject: str, body: str
    ) -> Any: ...


class MemoryService(Protocol):
    # Conversation history/token-window (Component 7). Returns recent messages
    # (each exposing `.direction` and `.text`), oldest-first.
    def get_recent(
        self, conversation_id: str, limit: int = 15, since: str | None = None
    ) -> list[Message]: ...


class ClientChannelRepository(Protocol):
    """Bot-facing slice: only the two resolution lookups `ChannelResolutionService`
    needs. Full CRUD (channel connect/disconnect, used by the dashboard) is
    deliberately not ported here — out of bot-logic scope."""

    def find_by_type_and_external_id(
        self, channel_type: ChannelType, external_id: str
    ) -> Any: ...

    def find_by_type_and_any_identifier(
        self, channel_type: ChannelType, identifiers: list[str]
    ) -> Any: ...


class ChannelResolutionService(Protocol):
    def resolve_incoming_channel(self, event: IncomingMessage) -> ResolvedChannel: ...


class ChannelProvider(Protocol):
    """Outbound + parsing surface of a channel (Instagram today).

    `parse_comment_webhook` / `reply_to_comment` / `send_private_reply_to_comment`
    are optional (only channels that support comments implement them); a provider
    without them simply never yields/handles comments."""

    channel: ChannelType

    def parse_webhook(self, payload: Any) -> list[IncomingMessage]: ...

    def send_message(
        self,
        *,
        access_token: str,
        channel_identifier: str,
        to: str,
        message: str,
        page_id: str | None = None,
        image_urls: list[str] | None = None,
    ) -> None: ...

    # Optional comment methods (duck-typed with getattr in the service):
    def parse_comment_webhook(self, payload: Any) -> list[IncomingComment]: ...

    def reply_to_comment(
        self, *, access_token: str, comment_id: str, message: str
    ) -> None: ...

    def send_private_reply_to_comment(
        self, *, access_token: str, channel_identifier: str, comment_id: str, message: str
    ) -> None: ...
