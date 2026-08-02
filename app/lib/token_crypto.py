"""Port of lib/token-crypto.ts — AES-256-GCM secret encryption at rest.

Faithful port of the `v1:iv:authTag:ciphertext` (all base64) format the TS
writes. The bot READ path only needs `decrypt_secret` (channel access tokens are
decrypted in `map_client_channel_row`); `encrypt_secret` is the write-path pair
(used by dashboard channel create/update) — ported alongside for round-trip
parity and testing.

Node's `crypto` AES-GCM keeps ciphertext and the 16-byte auth tag separate; the
Python `cryptography` `AESGCM` returns `ciphertext || tag`, so we split/join the
trailing 16 bytes to reproduce the exact wire format.

`decrypt_secret` passes through any value WITHOUT the `v1:` prefix unchanged
(rows written before encryption was introduced), so plaintext tokens work with
no key configured — the key is only required to (de)crypt a prefixed value.
"""

from __future__ import annotations

import base64
import os

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.config import Settings, get_settings

_ENCRYPTED_PREFIX = "v1"
_TAG_BYTES = 16  # AES-GCM auth tag length


def _get_key(settings: Settings | None) -> bytes:
    cfg = settings if settings is not None else get_settings()
    raw = cfg.token_encryption_key
    key = base64.b64decode(raw) if raw else b""
    if len(key) != 32:
        raise ValueError(
            "TOKEN_ENCRYPTION_KEY must decode to exactly 32 bytes (base64-encoded). "
            "Generate one with: openssl rand -base64 32"
        )
    return key


def encrypt_secret(plaintext: str, settings: Settings | None = None) -> str:
    """Encrypts a secret (e.g. a channel access token) for storage at rest."""
    key = _get_key(settings)
    iv = os.urandom(12)
    ct_and_tag = AESGCM(key).encrypt(iv, plaintext.encode("utf-8"), None)
    ciphertext, auth_tag = ct_and_tag[:-_TAG_BYTES], ct_and_tag[-_TAG_BYTES:]
    return ":".join(
        [
            _ENCRYPTED_PREFIX,
            base64.b64encode(iv).decode("ascii"),
            base64.b64encode(auth_tag).decode("ascii"),
            base64.b64encode(ciphertext).decode("ascii"),
        ]
    )


def decrypt_secret(stored: str, settings: Settings | None = None) -> str:
    """Decrypts a value written by encrypt_secret; non-prefixed values pass
    through unchanged."""
    if not stored.startswith(f"{_ENCRYPTED_PREFIX}:"):
        return stored
    parts = stored.split(":")
    if len(parts) != 4:
        raise ValueError("Malformed encrypted secret")
    _, iv_b64, auth_tag_b64, ciphertext_b64 = parts
    key = _get_key(settings)
    plaintext = AESGCM(key).decrypt(
        base64.b64decode(iv_b64),
        base64.b64decode(ciphertext_b64) + base64.b64decode(auth_tag_b64),
        None,
    )
    return plaintext.decode("utf-8")
