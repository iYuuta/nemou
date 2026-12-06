"""Port of services/channel-resolution-service.ts.

Resolves an inbound webhook event to its client/channel: tries the exact
`external_id` match first, then falls back to a fuzzier lookup across both
`external_id` and `page_id` for whichever of `channel_identifier`/`page_id`
are present. Meta doesn't always send the same id the OAuth `/me` call
returned when the channel was connected — some Instagram webhook deliveries
(notably tester/development-mode accounts) key off a different id than
`external_id`, hence trying both candidate ids against both columns before
giving up.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import IncomingMessage, ResolvedChannel
from app.errors import AppError
from app.logging_config import log_error


class ChannelResolutionService:
    def __init__(self, channel_repository: Any) -> None:
        self._channel_repository = channel_repository

    def resolve_incoming_channel(self, event: IncomingMessage) -> ResolvedChannel:
        channel = self._channel_repository.find_by_type_and_external_id(
            event.channel, event.channel_identifier
        )

        if channel is None:
            candidates = [
                identifier
                for identifier in (event.channel_identifier, event.page_id)
                if identifier
            ]
            channel = self._channel_repository.find_by_type_and_any_identifier(
                event.channel, candidates
            )

        if channel is None:
            log_error(
                "channel_resolution_failed",
                {
                    "channel_type": event.channel,
                    "external_id": event.channel_identifier,
                    "page_id": event.page_id,
                    "external_user_id": event.external_user_id,
                },
                "Channel not found or inactive",
            )
            raise AppError("Channel not found or inactive", 404, "CHANNEL_NOT_FOUND")

        return ResolvedChannel(
            client_id=channel.client_id,
            channel_id=channel.id,
            channel_type=channel.channel_type,
            access_token=channel.access_token,
            external_id=channel.external_id,
            page_id=channel.page_id,
        )
