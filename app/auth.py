"""Session auth: the identity layer that feeds the tenancy seam.

Sessions are server-side and opaque: `create_session` mints a random token,
stores only its hash, and returns the raw token to set as an httpOnly cookie.
`get_current_session` reads that cookie, looks the row up by hash, and rejects
anything expired/revoked/forged — a tampered cookie hashes to no row, so a
client cannot become another user.

This module knows nothing about org isolation; it only answers "who is this
request?". app.tenancy.get_tenant_context consumes `get_current_session` as its
identity input (the one seam), then applies the unchanged membership gate.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import Cookie, Depends, HTTPException, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import get_db
from app.models import AuthSession, User
from app.security import hash_token, new_token


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_session(db: Session, user: User, current_org_id=None) -> str:
    """Create a session row and return the RAW token (store the hash only)."""
    token = new_token()
    db.add(AuthSession(
        user_id=user.id,
        current_org_id=current_org_id,
        token_hash=hash_token(token),
        expires_at=_now() + timedelta(seconds=settings.session_ttl_seconds),
    ))
    return token


def resolve_session(db: Session, token: str | None) -> AuthSession | None:
    if not token:
        return None
    row = db.execute(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    ).scalar_one_or_none()
    if row is None or row.revoked_at is not None:
        return None
    expires = row.expires_at
    if expires.tzinfo is None:
        expires = expires.replace(tzinfo=timezone.utc)
    if expires <= _now():
        return None
    return row


def set_session_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=settings.session_ttl_seconds,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(
        key=settings.session_cookie_name,
        httponly=True,
        secure=settings.session_cookie_secure,
        samesite=settings.session_cookie_samesite,
        path="/",
    )


def get_current_session(
    db: Session = Depends(get_db),
    session_token: str | None = Cookie(default=None, alias=settings.session_cookie_name),
) -> AuthSession:
    """Dependency: the verified session, or 401. This is the identity input the
    tenancy seam depends on (replacing the old X-Dev-User-Email header).
    """
    session = resolve_session(db, session_token)
    if session is None:
        raise HTTPException(status_code=401, detail="not authenticated")
    return session


def get_current_user(session: AuthSession = Depends(get_current_session)) -> User:
    return session.user
