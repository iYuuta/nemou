"""log_token_usage: token counts must survive a scrolled-away terminal, so
they're also appended to logs/token_usage.log (one JSON line per call)."""

from __future__ import annotations

import json

from app.logging_config import _TOKEN_USAGE_LOG_PATH, log_token_usage


def test_log_token_usage_appends_json_line_to_file():
    before = _TOKEN_USAGE_LOG_PATH.read_text().splitlines() if _TOKEN_USAGE_LOG_PATH.exists() else []

    log_token_usage(
        {
            "callType": "chat",
            "clientId": "client-1",
            "model": "gemini-3.5-flash-lite",
            "promptTokens": 123,
            "candidatesTokens": 45,
            "thoughtsTokens": 0,
            "totalTokens": 168,
        }
    )

    after = _TOKEN_USAGE_LOG_PATH.read_text().splitlines()
    assert len(after) == len(before) + 1
    line = json.loads(after[-1])
    assert line == {
        "message": "token_usage",
        "callType": "chat",
        "clientId": "client-1",
        "model": "gemini-3.5-flash-lite",
        "promptTokens": 123,
        "candidatesTokens": 45,
        "thoughtsTokens": 0,
        "totalTokens": 168,
    }
