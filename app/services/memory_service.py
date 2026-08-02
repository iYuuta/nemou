"""Port of services/conversation-memory-service.ts.

FAITHFUL to the source, which is — in full — a thin wrapper over
`messageRepository.listRecent`:

    export class ConversationMemoryService {
      constructor(private readonly messageRepository: MessageRepository) {}
      getRecent(conversationId: string, limit = 15, since?: string) {
        return this.messageRepository.listRecent(conversationId, limit, since);
      }
    }

There is NO token-budget estimation, no oldest→newest trimming beyond `limit`,
and no summary insertion anywhere in the source — that logic does not exist and
is deliberately NOT invented here (see the Component 7 flags). The only
"context-window management" is the two arguments forwarded to `list_recent`:

  * `limit` (default 15) — the hard cap on how many recent messages come back;
  * `since` — the conversation's `resetAt`, so a 24h-rollover / post-handoff
    reset excludes everything before the reset from the model's context.

Both of those behaviors (the `.limit(...)`, the `> since` filter, and the
oldest-first ordering) live in `SupabaseMessageRepository.list_recent`
(Component 2) and are covered by its tests; this service just forwards to it.

The class satisfies the `MemoryService` port in `app/domain/ports.py`
structurally (Python Protocols need no explicit inheritance — same as every
other repo/provider ↔ port pairing in this codebase).
"""

from __future__ import annotations

from app.domain.entities import Message
from app.domain.ports import MessageRepository


class ConversationMemoryService:
    def __init__(self, message_repository: MessageRepository) -> None:
        self._message_repository = message_repository

    def get_recent(
        self, conversation_id: str, limit: int = 15, since: str | None = None
    ) -> list[Message]:
        return self._message_repository.list_recent(conversation_id, limit, since)
