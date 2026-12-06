"""Port of lib/webhook-signature.ts — Meta `x-hub-signature-256` verification.

The TS reads the raw body as a string and HMACs it as utf-8; here we HMAC the
raw request bytes directly, which is equivalent (and strictly more correct)
because the bytes Meta signed are exactly those bytes.

Faithfulness notes:
- We compare raw bytes (via `bytes.fromhex`) rather than hex strings, so the
  comparison is case-insensitive over the hex digits, matching the TS
  `Buffer.from(sig, "hex")` + `timingSafeEqual` behavior.
- The TS `Buffer.from(badHex, "hex")` silently truncates malformed hex, which
  then fails the length check and yields "Signature mismatch" (403). Python's
  `bytes.fromhex` raises on malformed input, so we catch that and raise the same
  403 — identical outcome, just reached a step earlier.
- Header parsing mirrors `header.split("=")` + destructuring: `algorithm` is the
  first segment, `signature` the second (extra `=`-segments are ignored).
"""

from __future__ import annotations

import hashlib
import hmac

from app.errors import AppError


def verify_meta_signature(*, payload: bytes, signature_header: str | None, app_secret: str) -> None:
    if not signature_header:
        raise AppError("Missing signature header", 403, "INVALID_SIGNATURE")

    parts = signature_header.split("=")
    algorithm = parts[0]
    signature = parts[1] if len(parts) > 1 else None
    if algorithm != "sha256" or not signature:
        raise AppError("Malformed signature header", 403, "INVALID_SIGNATURE")

    digest = hmac.new(app_secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()

    try:
        left = bytes.fromhex(signature)
    except ValueError:
        # Malformed hex — TS reaches the same 403 via a length mismatch.
        raise AppError("Signature mismatch", 403, "INVALID_SIGNATURE")
    right = bytes.fromhex(digest)

    if len(left) != len(right) or not hmac.compare_digest(left, right):
        raise AppError("Signature mismatch", 403, "INVALID_SIGNATURE")
