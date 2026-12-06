"""Port of repositories/supabase/webhook-idempotency-repository.ts.

The claim/release contract is the load-bearing half of webhook idempotency
(the other half is the `processed_webhook_ids` UNIQUE constraint in schema.sql):

- claim: INSERT the id. Success -> True (first time). A unique-violation
  (pg code 23505) -> False (already processed). Any other error -> a hard
  AppError. supabase-js returned `{ error }`; supabase-py raises, so the 23505
  check moves into an `except`.
- release: best-effort DELETE. Runs inside failure handling, so a delete error
  is logged and NEVER re-raised (it must not mask the original error).

Port note: the TS `Sentry.captureException` calls are observability, not
behavior; they are replaced by `log_error` (Sentry is not ported — infra). The
raised AppError / return values are identical to the source.
"""

from __future__ import annotations

from typing import Any

from app.domain.entities import ChannelType
from app.errors import AppError
from app.lib.supabase_client import get_supabase
from app.logging_config import log_error
from app.repositories._supabase_util import enum_value, error_code


class SupabaseWebhookIdempotencyRepository:
    def __init__(self, client: Any | None = None) -> None:
        self._client = client

    @property
    def _db(self) -> Any:
        return self._client if self._client is not None else get_supabase()

    def claim_message_id(
        self, *, message_id: str, channel_type: ChannelType, channel_identifier: str
    ) -> bool:
        try:
            try:
                self._db.table("processed_webhook_ids").insert(
                    {
                        "message_id": message_id,
                        "channel_type": enum_value(channel_type),
                        "channel_identifier": channel_identifier,
                    }
                ).execute()
                return True
            except Exception as error:  # noqa: BLE001
                if error_code(error) == "23505":
                    return False
                raise AppError(
                    "Failed to claim webhook message id",
                    500,
                    "WEBHOOK_IDEMPOTENCY_FAILED",
                )
        except Exception as error:  # noqa: BLE001 — mirror TS outer try/catch (log + rethrow)
            log_error(
                "webhook_idempotency_claim_failed",
                {"message_id": message_id, "channel_type": enum_value(channel_type)},
                error,
            )
            raise

    def release_message_id(
        self, *, message_id: str, channel_type: ChannelType, channel_identifier: str
    ) -> None:
        # Best-effort: never re-raise — this runs inside failure handling.
        try:
            self._db.table("processed_webhook_ids").delete().eq(
                "message_id", message_id
            ).eq("channel_type", enum_value(channel_type)).eq(
                "channel_identifier", channel_identifier
            ).execute()
        except Exception as error:  # noqa: BLE001
            log_error(
                "webhook_idempotency_release_failed",
                {"message_id": message_id, "channel_type": enum_value(channel_type)},
                error,
            )
