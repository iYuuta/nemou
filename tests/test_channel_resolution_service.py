"""NEW tests for the ported ChannelResolutionService."""

from __future__ import annotations

import pytest

from app.domain.entities import ChannelType, ClientChannel, IncomingMessage
from app.errors import AppError
from app.services.channel_resolution_service import ChannelResolutionService


def _channel(**overrides) -> ClientChannel:
    base = dict(
        id="chan-1", client_id="client-1", channel_type=ChannelType.INSTAGRAM,
        external_id="PAGE_1", page_id="PAGE_1", access_token="tok",
        status="ACTIVE", created_at="t", updated_at="t",
    )
    base.update(overrides)
    return ClientChannel(**base)


def _event(*, channel_identifier="PAGE_1", page_id="PAGE_2") -> IncomingMessage:
    return IncomingMessage(
        channel=ChannelType.INSTAGRAM, external_user_id="CUST", external_message_id="m1",
        channel_identifier=channel_identifier, text="hi", timestamp="t", raw_payload={},
        page_id=page_id,
    )


class FakeChannelRepo:
    def __init__(self, *, by_external_id=None, by_any_identifier=None):
        self._by_external_id = by_external_id
        self._by_any_identifier = by_any_identifier
        self.external_id_calls = []
        self.any_identifier_calls = []

    def find_by_type_and_external_id(self, channel_type, external_id):
        self.external_id_calls.append((channel_type, external_id))
        return self._by_external_id

    def find_by_type_and_any_identifier(self, channel_type, identifiers):
        self.any_identifier_calls.append((channel_type, identifiers))
        return self._by_any_identifier


def test_resolves_directly_on_external_id_match():
    channel = _channel()
    repo = FakeChannelRepo(by_external_id=channel)
    service = ChannelResolutionService(repo)

    resolved = service.resolve_incoming_channel(_event())

    assert resolved.client_id == "client-1"
    assert resolved.channel_id == "chan-1"
    assert resolved.access_token == "tok"
    assert repo.any_identifier_calls == []  # never needed the fallback


def test_falls_back_to_any_identifier_with_both_candidates():
    channel = _channel()
    repo = FakeChannelRepo(by_external_id=None, by_any_identifier=channel)
    service = ChannelResolutionService(repo)

    resolved = service.resolve_incoming_channel(_event(channel_identifier="PAGE_1", page_id="PAGE_2"))

    assert resolved.client_id == "client-1"
    assert repo.any_identifier_calls == [(ChannelType.INSTAGRAM, ["PAGE_1", "PAGE_2"])]


def test_fallback_drops_missing_page_id():
    repo = FakeChannelRepo(by_external_id=None, by_any_identifier=None)
    service = ChannelResolutionService(repo)

    with pytest.raises(AppError):
        service.resolve_incoming_channel(_event(channel_identifier="PAGE_1", page_id=None))

    assert repo.any_identifier_calls == [(ChannelType.INSTAGRAM, ["PAGE_1"])]


def test_not_found_raises_404_channel_not_found():
    repo = FakeChannelRepo(by_external_id=None, by_any_identifier=None)
    service = ChannelResolutionService(repo)

    with pytest.raises(AppError) as exc:
        service.resolve_incoming_channel(_event())

    assert exc.value.status_code == 404
    assert exc.value.code == "CHANNEL_NOT_FOUND"
