"""Password hashing + opaque-token primitives. Vetted libraries only.

Passwords: argon2id via argon2-cffi (memory-hard, the current OWASP-preferred
KDF). Never plaintext, never homegrown.

Tokens (sessions, invites, resets, verification): a random 256-bit opaque
string handed to the client; only its SHA-256 is stored, so a database leak
does not expose live tokens and there is nothing in the token to forge — it is
a random lookup key validated against the store.
"""
from __future__ import annotations

import hashlib
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

_ph = PasswordHasher()

# Precomputed hash used to burn ~equal CPU when the user/credential is absent,
# so "no such user" and "wrong password" are not trivially distinguishable by
# response time.
_DUMMY_HASH = _ph.hash("apiary-timing-equalizer")


def hash_password(password: str) -> str:
    return _ph.hash(password)


def verify_password(password_hash: str | None, password: str) -> bool:
    """Constant-ish time verify. If there is no stored hash, still perform a
    dummy verify so timing does not reveal account existence.
    """
    if not password_hash:
        try:
            _ph.verify(_DUMMY_HASH, password)
        except VerifyMismatchError:
            pass
        return False
    try:
        return _ph.verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    try:
        return _ph.check_needs_rehash(password_hash)
    except InvalidHashError:
        return True


def new_token() -> str:
    """A fresh opaque token to hand to a client (cookie / invite link)."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """The stored form of a token (never store the raw token)."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()
