"""Port of repositories/supabase/conversation-repository.ts.

Contains both `SupabaseConversationRepository` and `SupabaseMessageRepository`
(same file as the TS). The load-bearing behaviors preserved:

- find_or_create: unique on (client_channel_id, external_user_id). On read, a
  conversation idle > 24h is RESET in place (state + metadata) and reloaded —
  never a second row. A concurrent-insert unique violation (23505) is recovered
  by re-reading the existing row.
- update_metadata: prefers the atomic `merge_conversation_metadata` RPC; if that
  RPC is unavailable (migration not applied), it falls back to a non-atomic
  read-merge-write. Metadata keys are the app's camelCase JSON contract.
- reset_conversation: REPLACES metadata entirely with a fresh `resetAt`
  (state -> NEW), unlike update_metadata which shallow-merges.
- list_recent: newest-first fetch (optionally bounded by `since` > resetAt),
  then reversed to chronological order.

Port notes: supabase-js `{ data, error }` becomes supabase-py raise-on-error
(see `_supabase_util.run_query`). Sentry captures are replaced by log_error
(infra, not behavior). A `client` is injected for testability in place of the
TS module-level `platformSupabase`.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from app.domain.entities import (
    ChannelType,
    Conversation,
    ConversationState,
    Message,
    MessageDirection,
)
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.lib.timefmt import now_iso, parse_iso
from app.logging_config import log_error, logger
from app.repositories._supabase_util import enum_value, error_code, run_query
from app.repositories.mappers import map_conversation_row, map_message_row


class SupabaseConversationRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def find_or_create_by_external_user(
        self,
        *,
        client_id: str,
        client_channel_id: str,
        channel: ChannelType,
        external_user_id: str,
    ) -> Conversation:
        try:
            existing = run_query(
                self._db.table("conversations")
                .select("*")
                .eq("client_id", client_id)
                .eq("client_channel_id", client_channel_id)
                .eq("external_user_id", external_user_id)
                .maybe_single(),
                message="Failed to query conversation",
                code="CONVERSATION_QUERY_FAILED",
            )
            if existing.data:
                last_updated = parse_iso(str(existing.data["updated_at"]))
                hours_since = (
                    datetime.now(timezone.utc) - last_updated
                ).total_seconds() / 3600
                if hours_since > 24:
                    self.reset_conversation(existing.data["id"])
                    reset = run_query(
                        self._db.table("conversations")
                        .select("*")
                        .eq("id", existing.data["id"])
                        .single(),
                        message="Failed to reset conversation",
                        code="CONVERSATION_RESET_FAILED",
                    )
                    if not reset.data:
                        raise AppError(
                            "Failed to reset conversation", 500, "CONVERSATION_RESET_FAILED"
                        )
                    return map_conversation_row(reset.data)
                return map_conversation_row(existing.data)

            try:
                created = (
                    self._db.table("conversations")
                    .insert(
                        {
                            "client_id": client_id,
                            "client_channel_id": client_channel_id,
                            "channel": enum_value(channel),
                            "external_user_id": external_user_id,
                            "state": "NEW",
                        }
                    )
                    .execute()
                )
                created_data = created.data[0] if created.data else None
            except Exception as insert_error:  # noqa: BLE001
                # A concurrent insert for the same (channel, user) already won the
                # unique constraint — re-read and return that row instead of failing.
                if error_code(insert_error) == "23505":
                    retry = (
                        self._db.table("conversations")
                        .select("*")
                        .eq("client_id", client_id)
                        .eq("client_channel_id", client_channel_id)
                        .eq("external_user_id", external_user_id)
                        .maybe_single()
                        .execute()
                    )
                    if retry and retry.data:
                        return map_conversation_row(retry.data)
                raise AppError(
                    "Failed to create conversation", 500, "CONVERSATION_CREATE_FAILED"
                )

            if not created_data:
                raise AppError(
                    "Failed to create conversation", 500, "CONVERSATION_CREATE_FAILED"
                )
            return map_conversation_row(created_data)
        except Exception as error:  # noqa: BLE001 — mirror TS outer Sentry+rethrow
            log_error("conversation_find_or_create_failed", {"client_id": client_id}, error)
            raise

    def update_state(self, conversation_id: str, state: ConversationState) -> None:
        try:
            run_query(
                self._db.table("conversations")
                .update({"state": enum_value_state(state), "updated_at": now_iso()})
                .eq("id", conversation_id),
                message="Failed to update conversation state",
                code="CONVERSATION_STATE_UPDATE_FAILED",
            )
        except Exception as error:  # noqa: BLE001
            log_error("conversation_update_state_failed", {"conversation_id": conversation_id}, error)
            raise

    def update_metadata(self, conversation_id: str, metadata: dict[str, Any]) -> None:
        try:
            # Preferred path: atomic server-side merge (immune to the lost-update
            # race between two concurrent messages from the same customer).
            try:
                self._db.rpc(
                    "merge_conversation_metadata",
                    {"p_id": conversation_id, "p_patch": metadata},
                ).execute()
                return
            except Exception as rpc_error:  # noqa: BLE001
                # The migration adding the RPC may not be applied yet — fall back
                # to a non-atomic read-merge-write so the app keeps working.
                logger.warning(
                    "merge_conversation_metadata rpc unavailable; using read-merge-write",
                    {"conversationId": conversation_id, "error": str(rpc_error)},
                )

            try:
                existing = (
                    self._db.table("conversations")
                    .select("metadata")
                    .eq("id", conversation_id)
                    .single()
                    .execute()
                )
                existing_metadata = existing.data.get("metadata") if existing.data else None
            except Exception:  # noqa: BLE001 — mirror TS `existing.data?.metadata ?? {}`
                existing_metadata = None

            merged = {**(existing_metadata or {}), **metadata}

            run_query(
                self._db.table("conversations")
                .update({"metadata": merged, "updated_at": now_iso()})
                .eq("id", conversation_id),
                message="Failed to update conversation metadata",
                code="CONVERSATION_METADATA_UPDATE_FAILED",
            )
        except Exception as error:  # noqa: BLE001
            log_error("conversation_update_metadata_failed", {"conversation_id": conversation_id}, error)
            raise

    def reset_conversation(self, conversation_id: str) -> None:
        try:
            run_query(
                self._db.table("conversations")
                .update(
                    {
                        "state": "NEW",
                        "metadata": {"resetAt": now_iso()},
                        "updated_at": now_iso(),
                    }
                )
                .eq("id", conversation_id),
                message="Failed to reset conversation",
                code="CONVERSATION_RESET_FAILED",
            )
        except Exception as error:  # noqa: BLE001
            log_error("conversation_reset_failed", {"conversation_id": conversation_id}, error)
            raise


class SupabaseMessageRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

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
    ) -> Message:
        try:
            created = run_query(
                self._db.table("messages").insert(
                    {
                        "conversation_id": conversation_id,
                        "client_id": client_id,
                        "channel": enum_value(channel),
                        "direction": enum_value_direction(direction),
                        "external_message_id": external_message_id,  # `?? null`
                        "text": text,
                        "metadata": metadata if metadata is not None else {},
                    }
                ),
                message="Failed to append message",
                code="MESSAGE_APPEND_FAILED",
            )
            data = created.data[0] if created.data else None
            if not data:
                raise AppError("Failed to append message", 500, "MESSAGE_APPEND_FAILED")
            return map_message_row(data)
        except Exception as error:  # noqa: BLE001
            log_error("message_append_failed", {"client_id": client_id}, error)
            raise

    def count_inbound_since(self, client_id: str, since_iso: str) -> int:
        resp = run_query(
            self._db.table("messages")
            .select("id", count="exact", head=True)
            .eq("client_id", client_id)
            .eq("direction", "INBOUND")
            .gte("created_at", since_iso),
            message="Failed to count messages",
            code="MESSAGE_COUNT_FAILED",
        )
        return resp.count or 0

    def list_recent(
        self, conversation_id: str, limit: int, since: str | None = None
    ) -> list[Message]:
        try:
            builder = (
                self._db.table("messages")
                .select("*")
                .eq("conversation_id", conversation_id)
                .order("created_at", desc=True)
                .limit(limit)
            )
            if since:
                builder = builder.gt("created_at", since)
            resp = run_query(
                builder, message="Failed to list messages", code="MESSAGE_LIST_FAILED"
            )
            if resp.data is None:
                raise AppError("Failed to list messages", 500, "MESSAGE_LIST_FAILED")
            # newest-first from the DB -> reverse to chronological order.
            return list(reversed([map_message_row(row) for row in resp.data]))
        except Exception as error:  # noqa: BLE001
            log_error("message_list_recent_failed", {"conversation_id": conversation_id}, error)
            raise


def enum_value_state(state: Any) -> Any:
    return state.value if isinstance(state, ConversationState) else state


def enum_value_direction(direction: Any) -> Any:
    return direction.value if isinstance(direction, MessageDirection) else direction
