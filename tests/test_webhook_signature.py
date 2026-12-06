"""Tests for app.lib.webhook_signature (port of lib/webhook-signature.ts).

These assert the ported behavior against the TS semantics (the TS itself has no
tests to diff against, so these are new).
"""

from __future__ import annotations

import hashlib
import hmac

import pytest

from app.errors import AppError
from app.lib.webhook_signature import verify_meta_signature

SECRET = "top-secret"
BODY = b'{"object":"instagram","entry":[]}'


def _valid_header(payload: bytes = BODY, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), payload, hashlib.sha256).hexdigest()


def test_valid_signature_passes() -> None:
    # No exception == pass.
    verify_meta_signature(payload=BODY, signature_header=_valid_header(), app_secret=SECRET)


def test_missing_header_raises_403() -> None:
    with pytest.raises(AppError) as exc:
        verify_meta_signature(payload=BODY, signature_header=None, app_secret=SECRET)
    assert exc.value.status_code == 403
    assert exc.value.code == "INVALID_SIGNATURE"
    assert exc.value.message == "Missing signature header"


def test_wrong_algorithm_is_malformed() -> None:
    header = "sha1=" + hmac.new(SECRET.encode(), BODY, hashlib.sha1).hexdigest()
    with pytest.raises(AppError) as exc:
        verify_meta_signature(payload=BODY, signature_header=header, app_secret=SECRET)
    assert exc.value.message == "Malformed signature header"
    assert exc.value.status_code == 403


def test_header_without_equals_is_malformed() -> None:
    with pytest.raises(AppError) as exc:
        verify_meta_signature(payload=BODY, signature_header="sha256", app_secret=SECRET)
    assert exc.value.message == "Malformed signature header"


def test_empty_signature_segment_is_malformed() -> None:
    with pytest.raises(AppError) as exc:
        verify_meta_signature(payload=BODY, signature_header="sha256=", app_secret=SECRET)
    assert exc.value.message == "Malformed signature header"


def test_signature_mismatch_raises() -> None:
    header = "sha256=" + hmac.new(b"wrong-secret", BODY, hashlib.sha256).hexdigest()
    with pytest.raises(AppError) as exc:
        verify_meta_signature(payload=BODY, signature_header=header, app_secret=SECRET)
    assert exc.value.message == "Signature mismatch"
    assert exc.value.code == "INVALID_SIGNATURE"


def test_tampered_payload_mismatches() -> None:
    header = _valid_header(BODY)
    with pytest.raises(AppError) as exc:
        verify_meta_signature(payload=BODY + b" ", signature_header=header, app_secret=SECRET)
    assert exc.value.message == "Signature mismatch"


def test_malformed_hex_signature_maps_to_mismatch() -> None:
    # TS `Buffer.from("zz...","hex")` silently truncates -> length mismatch ->
    # "Signature mismatch". We reach the same 403 by catching the fromhex error.
    with pytest.raises(AppError) as exc:
        verify_meta_signature(
            payload=BODY, signature_header="sha256=zzzz", app_secret=SECRET
        )
    assert exc.value.message == "Signature mismatch"
    assert exc.value.status_code == 403


def test_uppercase_hex_is_accepted() -> None:
    # Byte comparison is case-insensitive over hex digits, matching TS
    # Buffer.from(sig, "hex"). Uppercase the valid digest and it should still pass.
    digest = hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest().upper()
    verify_meta_signature(
        payload=BODY, signature_header=f"sha256={digest}", app_secret=SECRET
    )
