"""Append qualified leads to a client's Google Sheet.

READY BUT NOT WIRED IN — no call site invokes this today; leads still go to
the `leads` table only. It exists so a client that wants their leads in a
sheet is a DB row change (`lead_sink_type = 'GOOGLE_SHEETS'`) plus sharing
the sheet with the service account.

Auth: one platform-wide service account (`GOOGLE_SERVICE_ACCOUNT_JSON`), used
via the OAuth2 JWT-bearer flow — we sign an assertion with google-auth's
crypt/jwt helpers and exchange it for an access token over httpx, so no extra
HTTP stack is pulled in alongside the codebase's existing httpx convention.
The token is cached on the instance until shortly before it expires.

The owner must share the target spreadsheet with the service account's
`client_email` (Editor) or the append 403s.
"""

from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from google.auth import crypt, jwt

from app.config import Settings, get_settings
from app.errors import AppError
from app.lib.retry import with_retry
from app.providers.lead_sinks.base import LeadSinkBase

_TOKEN_URL = "https://oauth2.googleapis.com/token"
_SCOPE = "https://www.googleapis.com/auth/spreadsheets"
_APPEND_URL = (
    "https://sheets.googleapis.com/v4/spreadsheets/{spreadsheet_id}"
    "/values/{range}:append"
)
# Refresh a little early so a token can't expire mid-request.
_TOKEN_EXPIRY_SKEW_SECONDS = 60


class GoogleSheetsLeadSink(LeadSinkBase):
    def __init__(
        self,
        *,
        spreadsheet_id: str | None,
        sheet_name: str = "Leads",
        columns: list[str] | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._spreadsheet_id = spreadsheet_id
        self._sheet_name = sheet_name or "Leads"
        # Optional explicit column order from the client's config. When set,
        # each lead becomes [timestamp, <those fields in order>] so the sheet
        # has stable columns; without it, lead_data is an open dict whose key
        # order varies per lead, so it's written as one JSON cell instead.
        self._columns = columns
        self._settings = settings
        self._access_token: str | None = None
        self._access_token_expires_at: float = 0.0

    @property
    def _cfg(self) -> Settings:
        return self._settings if self._settings is not None else get_settings()

    def push_lead(self, lead_data: dict[str, Any]) -> None:
        raw_credentials = (self._cfg.google_service_account_json or "").strip()
        spreadsheet_id = (self._spreadsheet_id or "").strip()
        # Unconfigured is a no-op, not a failure — matches the notifiers.
        if not raw_credentials or not spreadsheet_id:
            return

        service_account_info = json.loads(raw_credentials)
        token = self._get_access_token(service_account_info)
        row = self._build_row(lead_data)

        def _call() -> None:
            response = httpx.post(
                _APPEND_URL.format(
                    spreadsheet_id=spreadsheet_id, range=f"{self._sheet_name}!A1"
                ),
                params={
                    "valueInputOption": "USER_ENTERED",
                    "insertDataOption": "INSERT_ROWS",
                },
                headers={"Authorization": f"Bearer {token}"},
                json={"values": [row]},
            )
            if not response.is_success:
                raise AppError(
                    "Google Sheets lead append failed", 502, "SHEETS_LEAD_PUSH_FAILED"
                )

        with_retry(_call)

    def _build_row(self, lead_data: dict[str, Any]) -> list[str]:
        timestamp = datetime.now(timezone.utc).isoformat()
        if self._columns:
            return [timestamp, *(_cell(lead_data.get(c)) for c in self._columns)]
        return [timestamp, json.dumps(lead_data, ensure_ascii=False)]

    def _get_access_token(self, service_account_info: dict[str, Any]) -> str:
        now = time.time()
        if self._access_token and now < self._access_token_expires_at:
            return self._access_token

        issued_at = int(now)
        expires_at = issued_at + 3600
        signer = crypt.RSASigner.from_service_account_info(service_account_info)
        assertion = jwt.encode(
            signer,
            {
                "iss": service_account_info["client_email"],
                "scope": _SCOPE,
                "aud": _TOKEN_URL,
                "iat": issued_at,
                "exp": expires_at,
            },
        )

        response = httpx.post(
            _TOKEN_URL,
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        if not response.is_success:
            raise AppError(
                "Google service-account token exchange failed",
                502,
                "SHEETS_AUTH_FAILED",
            )

        payload = response.json()
        token = payload.get("access_token")
        if not token:
            raise AppError(
                "Google service-account token exchange returned no token",
                502,
                "SHEETS_AUTH_FAILED",
            )

        self._access_token = token
        self._access_token_expires_at = (
            now + int(payload.get("expires_in", 3600)) - _TOKEN_EXPIRY_SKEW_SECONDS
        )
        return token


def _cell(value: Any) -> str:
    """Sheets cells are strings; nested structures (a product list, say) are
    JSON-encoded rather than stringified into Python repr."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float, bool)):
        return str(value)
    return json.dumps(value, ensure_ascii=False)
