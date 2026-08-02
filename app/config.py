"""Port of the relevant subset of lib/env.ts.

Only the config the currently-ported components need is defined. Later
components will add their own fields (GEMINI_*, TOKEN_ENCRYPTION_KEY,
notification creds, etc.) — this is intentionally partial, mirroring the
incremental port. The SUPABASE_URL / SUPABASE_SERVICE_ROLE_KEY fallback chain
and the production WEBHOOK_VERIFY_TOKEN guard are ported faithfully.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_DEV_WEBHOOK_TOKEN = "dev-webhook-token"
_DEV_SUPABASE_URL = "http://127.0.0.1:54321"
_DEV_SERVICE_ROLE = "dev-service-role"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    node_env: str = "development"

    # Meta / webhook
    meta_app_secret: str
    webhook_verify_token: str = _DEV_WEBHOOK_TOKEN

    # Supabase (service-role). Fallback chain mirrors env.ts:
    # SUPABASE_* -> PLATFORM_SUPABASE_* -> local dev default.
    supabase_url: str | None = None
    supabase_service_role_key: str | None = None
    platform_supabase_url: str | None = None
    platform_supabase_service_role_key: str | None = None

    # Rate limiting
    rate_limit_window_ms: int = 60000
    rate_limit_max_requests: int = 120

    # Gemini (env.ts defaults). GEMINI_API_KEY is optional at config time; the
    # provider raises GEMINI_NOT_CONFIGURED at call time when it's missing.
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-1.5-pro"
    gemini_embedding_model: str = "models/gemini-embedding-2"
    gemini_embedding_dimensions: int = 3072

    # NEW (not in the ported TS source): dedicated model for the image-to-product
    # disambiguation call. Verified against the live models.list endpoint — this
    # id exists; the previous default ("gemini3.5-flash-lite", no hyphen) did not
    # and would have 404'd on the first real image turn.
    gemini_image_match_model: str = "gemini-3.5-flash-lite"

    # AES-256-GCM key (base64, decodes to 32 bytes) for channel-token encryption.
    # env.ts requires it; kept optional here (like GEMINI_API_KEY) and validated
    # at use time — token_crypto raises if it's missing/invalid when actually
    # decrypting a prefixed value (plaintext tokens need no key).
    token_encryption_key: str | None = None

    # --- Owner notifications -------------------------------------------------
    # One app-level bot token shared by every client; the per-client chat id
    # lives in `clients.notifier_config` (see NotifierBase / get_notifier).
    # Shared secrets stay here and never go in a per-client DB row.
    # Optional at config time, but any client whose notifier_type is TELEGRAM
    # will raise TELEGRAM_TOKEN_MISSING (logged, isolated) when this is unset —
    # a misconfigured notifier is loud, never a silent no-op.
    telegram_bot_token: str | None = None

    # --- Lead sinks ----------------------------------------------------------
    # One app-level Google service account backs every client's sheet; the
    # per-client spreadsheet_id/sheet_name live in `clients.lead_sink_config`.
    # Raw JSON of the service-account key file (the whole `{...}` document).
    # GoogleSheetsLeadSink no-ops when this is missing.
    google_service_account_json: str | None = None

    @model_validator(mode="after")
    def _apply_fallbacks_and_guards(self) -> "Settings":
        # env.ts: fail closed in production if the verify token is still the
        # public dev default (anyone could pass Meta's verification challenge).
        if self.node_env == "production" and self.webhook_verify_token == _DEV_WEBHOOK_TOKEN:
            raise ValueError(
                "WEBHOOK_VERIFY_TOKEN must be set to a strong, non-default value in production."
            )

        object.__setattr__(
            self,
            "supabase_url",
            self.supabase_url or self.platform_supabase_url or _DEV_SUPABASE_URL,
        )
        object.__setattr__(
            self,
            "supabase_service_role_key",
            self.supabase_service_role_key
            or self.platform_supabase_service_role_key
            or _DEV_SERVICE_ROLE,
        )
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
