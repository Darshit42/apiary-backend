"""Application-level encryption for credentials at rest.

Fernet (AES-128-CBC + HMAC-SHA256, from the vetted `cryptography` library) with
a key from the environment. Stored PATs are encrypted with `encrypt()` before
they touch Postgres and only ever `decrypt()`-ed in memory at the moment we call
GitHub — the plaintext is never persisted, returned, or logged.

MultiFernet is used so a future key rotation can prepend a new key while old
ciphertexts still decrypt; today there is a single key.
"""
from __future__ import annotations

from cryptography.fernet import Fernet, InvalidToken, MultiFernet

from app.config import settings


class DecryptionError(RuntimeError):
    """Ciphertext could not be decrypted (wrong/rotated-away key or tampering)."""


def _cipher() -> MultiFernet:
    keys = [k.strip() for k in settings.credential_encryption_key.split(",") if k.strip()]
    if not keys:
        raise RuntimeError("CREDENTIAL_ENCRYPTION_KEY is not set")
    return MultiFernet([Fernet(k.encode()) for k in keys])


def encrypt(plaintext: str) -> str:
    return _cipher().encrypt(plaintext.encode()).decode()


def decrypt(ciphertext: str) -> str:
    try:
        return _cipher().decrypt(ciphertext.encode()).decode()
    except InvalidToken as exc:  # noqa: PERF203
        raise DecryptionError("could not decrypt credential") from exc
