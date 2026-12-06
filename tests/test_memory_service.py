"""NEW tests for the ported ConversationMemoryService.

The source is a thin forwarder over `messageRepository.listRecent`, so these
lock the forwarding contract (args passed through verbatim, default limit, since
propagation, ordering/results returned untouched). See the Component 7 flags for
why there are no token-budget / summary-insertion tests: that logic does not
exist in the source. The `limit` cap + `since` filter + oldest-first ordering
that DO constitute the window management live in `list_recent` (Component 2) and
are covered by tests/test_conversation_repository.py.
"""

from __future__ import annotations

from app.domain.entities import ChannelType, Message, MessageDirection
from app.services.memory_service import ConversationMemoryService


class FakeMessageRepository:
    def __init__(self, result=None):
        self._result = result if result is not None else []
        self.calls: list[tuple] = []

    def list_recent(self, conversation_id, limit, since=None):
        self.calls.append((conversation_id, limit, since))
        return self._result


def _msg(text, direction=MessageDirection.INBOUND):
    return Message(
        id="m", conversation_id="conv-1", client_id="client-1",
        channel=ChannelType.INSTAGRAM, direction=direction, text=text, created_at="t",
    )


def test_forwards_all_args_verbatim():
    repo = FakeMessageRepository()
    ConversationMemoryService(repo).get_recent("conv-1", 15, "2026-07-21T00:00:00.000Z")
    assert repo.calls == [("conv-1", 15, "2026-07-21T00:00:00.000Z")]


def test_default_limit_is_15():
    repo = FakeMessageRepository()
    ConversationMemoryService(repo).get_recent("conv-1")
    assert repo.calls == [("conv-1", 15, None)]


def test_since_defaults_to_none():
    repo = FakeMessageRepository()
    ConversationMemoryService(repo).get_recent("conv-1", 5)
    assert repo.calls == [("conv-1", 5, None)]


def test_custom_limit_and_since_passed_through():
    repo = FakeMessageRepository()
    ConversationMemoryService(repo).get_recent("conv-1", 3, "t0")
    assert repo.calls == [("conv-1", 3, "t0")]


def test_returns_repository_result_untouched():
    messages = [
        _msg("salam", MessageDirection.INBOUND),
        _msg("salam khouya", MessageDirection.OUTBOUND),
    ]
    repo = FakeMessageRepository(result=messages)
    result = ConversationMemoryService(repo).get_recent("conv-1")
    # same objects, same order — the service does not reorder or transform.
    assert result is messages
    assert [m.text for m in result] == ["salam", "salam khouya"]


def test_empty_history_returns_empty():
    repo = FakeMessageRepository(result=[])
    assert ConversationMemoryService(repo).get_recent("conv-1") == []


def test_structurally_satisfies_memory_service_port():
    # The webhook pipeline depends on the MemoryService port; confirm the class
    # exposes exactly the method the port (and webhook_service) call.
    from app.services.webhook_service import WebhookService  # noqa: F401

    service = ConversationMemoryService(FakeMessageRepository())
    assert hasattr(service, "get_recent")
    # matches the call webhook_service makes: get_recent(id, 15, since)
    service.get_recent("conv-1", 15, None)
