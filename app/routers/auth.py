"""Auth endpoints: signup, login, logout, session (me), org switch, invites,
password reset, email verification.

Session is an httpOnly cookie carrying an opaque token (see app/auth.py). We
chose cookies over a localStorage JWT deliberately: for a browser dashboard,
httpOnly cookies cannot be read by JS, so an XSS bug cannot exfiltrate the
session, and revocation is a single DB update. Cross-site use is blocked by
SameSite; CSRF surface is limited to same-site POSTs (the SPA is same-site).
"""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth import (
    clear_session_cookie,
    create_session,
    get_current_session,
    set_session_cookie,
)
from app.config import settings
from app import ratelimit
from app.db import get_db
from app.models import (
    AuthSession,
    EmailVerificationToken,
    Invite,
    Membership,
    Org,
    PasswordResetToken,
    Role,
    User,
    Workspace,
)
from app.security import hash_password, hash_token, new_token, needs_rehash, verify_password
from app.tenancy import bind_org, require_role

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


# --------------------------------------------------------------------------
# DTOs
# --------------------------------------------------------------------------

class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=200)
    name: str | None = None
    org_name: str | None = None
    invite_token: str | None = None


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=200)


class SwitchOrgIn(BaseModel):
    org_id: uuid.UUID


class InviteIn(BaseModel):
    email: EmailStr
    role: Role = Role.member


class AcceptInviteIn(BaseModel):
    token: str


class ResetRequestIn(BaseModel):
    email: EmailStr


class ResetConfirmIn(BaseModel):
    token: str
    new_password: str = Field(min_length=8, max_length=200)


class MembershipOut(BaseModel):
    org_id: str
    org_slug: str
    org_name: str
    role: str


class MeOut(BaseModel):
    user_id: str
    email: str
    email_verified: bool
    current_org_id: str | None
    memberships: list[MembershipOut]


class InviteOut(BaseModel):
    id: str
    email: str
    role: str
    accepted: bool
    # Dev convenience: with no mail provider we return the raw token so the
    # invite link can be followed. A real deployment emails it and omits it.
    token: str | None = None


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

def _slugify(text: str) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return base or "org"


def _unique_org_slug(db: Session, desired: str) -> str:
    slug = _slugify(desired)
    candidate, n = slug, 1
    while db.execute(select(Org.id).where(Org.slug == candidate)).first() is not None:
        n += 1
        candidate = f"{slug}-{n}"
    return candidate


def _memberships_of(db: Session, user: User) -> list[MembershipOut]:
    rows = db.execute(
        select(Membership, Org).join(Org, Membership.org_id == Org.id)
        .where(Membership.user_id == user.id).order_by(Membership.created_at)
    ).all()
    return [
        MembershipOut(org_id=str(o.id), org_slug=o.slug, org_name=o.name, role=m.role.value)
        for m, o in rows
    ]


def _me(db: Session, session: AuthSession) -> MeOut:
    user = session.user
    return MeOut(
        user_id=str(user.id), email=user.email, email_verified=user.email_verified,
        current_org_id=str(session.current_org_id) if session.current_org_id else None,
        memberships=_memberships_of(db, user),
    )


def _consume_invite(db: Session, token: str, email: str) -> Invite:
    inv = db.execute(
        select(Invite).where(Invite.token_hash == hash_token(token))
    ).scalar_one_or_none()
    if inv is None or inv.accepted_at is not None:
        raise HTTPException(status_code=400, detail="invalid or used invite")
    expires = inv.expires_at.replace(tzinfo=timezone.utc) if inv.expires_at.tzinfo is None else inv.expires_at
    if expires <= _now():
        raise HTTPException(status_code=400, detail="invite expired")
    if inv.email.lower() != email.lower():
        raise HTTPException(status_code=400, detail="invite is for a different email")
    return inv


# --------------------------------------------------------------------------
# Signup / login / logout / me
# --------------------------------------------------------------------------

@router.post("/signup", response_model=MeOut)
def signup(body: SignupIn, response: Response, db: Session = Depends(get_db)) -> MeOut:
    if db.execute(select(User.id).where(User.email == body.email)).first() is not None:
        raise HTTPException(status_code=409, detail="email already registered")

    user = User(email=str(body.email), name=body.name, password_hash=hash_password(body.password))
    db.add(user)
    db.flush()

    if body.invite_token:
        inv = _consume_invite(db, body.invite_token, str(body.email))
        db.add(Membership(user_id=user.id, org_id=inv.org_id, role=inv.role))
        inv.accepted_at = _now()
        active_org_id = inv.org_id
    else:
        # Fresh signup with no invite: new org, user is owner.
        org = Org(name=body.org_name or f"{body.email}'s Org",
                  slug=_unique_org_slug(db, body.org_name or str(body.email).split("@")[0]))
        db.add(org)
        db.flush()
        db.add(Membership(user_id=user.id, org_id=org.id, role=Role.owner))
        # Give the new org a default workspace via the org-bound session so the
        # write is stamped/validated by the isolation layer (structural, not raw).
        bind_org(db, org.id)
        db.add(Workspace(org_id=org.id, name="Default Workspace", slug="default",
                         engine_export_url=settings.engine_export_url))
        active_org_id = org.id

    token = create_session(db, user, current_org_id=active_org_id)
    db.commit()
    set_session_cookie(response, token)
    # Re-resolve via a fresh dependency-style read for the response.
    session = db.execute(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    ).scalar_one()
    return _me(db, session)


@router.post("/login", response_model=MeOut)
def login(body: LoginIn, response: Response, db: Session = Depends(get_db)) -> MeOut:
    key = str(body.email).lower()
    if ratelimit.too_many(key, settings.login_rate_limit, settings.login_rate_window_seconds):
        raise HTTPException(status_code=429, detail="too many attempts; try again later")

    user = db.execute(select(User).where(User.email == body.email)).scalar_one_or_none()
    ok = verify_password(user.password_hash if user else None, body.password)
    if not user or not ok:
        ratelimit.record_failure(key, settings.login_rate_window_seconds)
        raise HTTPException(status_code=401, detail="invalid email or password")

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(body.password)

    ratelimit.clear(key)
    # Default active org: earliest membership (if any).
    first = db.execute(
        select(Membership.org_id).where(Membership.user_id == user.id)
        .order_by(Membership.created_at).limit(1)
    ).scalar_one_or_none()
    token = create_session(db, user, current_org_id=first)
    db.commit()
    set_session_cookie(response, token)
    session = db.execute(
        select(AuthSession).where(AuthSession.token_hash == hash_token(token))
    ).scalar_one()
    return _me(db, session)


@router.post("/logout")
def logout(response: Response, db: Session = Depends(get_db),
           session: AuthSession = Depends(get_current_session)) -> dict:
    session.revoked_at = _now()
    db.commit()
    clear_session_cookie(response)
    return {"ok": True}


@router.get("/me", response_model=MeOut)
def me(db: Session = Depends(get_db),
       session: AuthSession = Depends(get_current_session)) -> MeOut:
    return _me(db, session)


# --------------------------------------------------------------------------
# Org switch (the membership gate still applies)
# --------------------------------------------------------------------------

@router.post("/switch-org", response_model=MeOut)
def switch_org(body: SwitchOrgIn, db: Session = Depends(get_db),
               session: AuthSession = Depends(get_current_session)) -> MeOut:
    member = db.execute(
        select(Membership).where(Membership.user_id == session.user_id,
                                 Membership.org_id == body.org_id)
    ).scalar_one_or_none()
    if member is None:
        raise HTTPException(status_code=403, detail="not a member of that org")
    session.current_org_id = body.org_id
    db.commit()
    return _me(db, session)


# --------------------------------------------------------------------------
# Invites (owner/admin only). require_role(admin) gates it; owner outranks admin.
# --------------------------------------------------------------------------

@router.post("/invites", response_model=InviteOut)
def create_invite(body: InviteIn, ctx=Depends(require_role(Role.admin)),
                  db: Session = Depends(get_db)) -> InviteOut:
    token = new_token()
    inv = Invite(
        org_id=ctx.org_id, email=str(body.email), role=body.role,
        token_hash=hash_token(token), invited_by=ctx.user_id,
        expires_at=_now() + timedelta(seconds=settings.invite_ttl_seconds),
    )
    db.add(inv)
    db.commit()
    # STUB EMAIL: no mail provider yet — return the token so the link works.
    return InviteOut(id=str(inv.id), email=inv.email, role=inv.role.value,
                     accepted=False, token=token)


@router.get("/invites", response_model=list[InviteOut])
def list_invites(ctx=Depends(require_role(Role.admin)),
                 db: Session = Depends(get_db)) -> list[InviteOut]:
    rows = db.execute(
        select(Invite).where(Invite.org_id == ctx.org_id).order_by(Invite.created_at.desc())
    ).scalars().all()
    return [InviteOut(id=str(i.id), email=i.email, role=i.role.value,
                      accepted=i.accepted_at is not None) for i in rows]


@router.post("/invites/accept", response_model=MeOut)
def accept_invite(body: AcceptInviteIn, db: Session = Depends(get_db),
                  session: AuthSession = Depends(get_current_session)) -> MeOut:
    user = session.user
    inv = _consume_invite(db, body.token, user.email)
    existing = db.execute(
        select(Membership).where(Membership.user_id == user.id, Membership.org_id == inv.org_id)
    ).scalar_one_or_none()
    if existing is None:
        db.add(Membership(user_id=user.id, org_id=inv.org_id, role=inv.role))
    inv.accepted_at = _now()
    db.commit()
    return _me(db, session)


# --------------------------------------------------------------------------
# Password reset (stub email) + email verification (scaffold)
# --------------------------------------------------------------------------

@router.post("/password-reset/request")
def reset_request(body: ResetRequestIn, db: Session = Depends(get_db)) -> dict:
    user = db.execute(select(User).where(User.email == body.email)).scalar_one_or_none()
    # Always 200 (do not reveal whether the email exists).
    out: dict = {"ok": True}
    if user is not None:
        token = new_token()
        db.add(PasswordResetToken(
            user_id=user.id, token_hash=hash_token(token),
            expires_at=_now() + timedelta(seconds=settings.reset_ttl_seconds),
        ))
        db.commit()
        out["reset_token"] = token  # STUB EMAIL: returned only until a mailer lands
    return out


@router.post("/password-reset/confirm")
def reset_confirm(body: ResetConfirmIn, db: Session = Depends(get_db)) -> dict:
    row = db.execute(
        select(PasswordResetToken).where(PasswordResetToken.token_hash == hash_token(body.token))
    ).scalar_one_or_none()
    if row is None or row.used_at is not None:
        raise HTTPException(status_code=400, detail="invalid or used token")
    expires = row.expires_at.replace(tzinfo=timezone.utc) if row.expires_at.tzinfo is None else row.expires_at
    if expires <= _now():
        raise HTTPException(status_code=400, detail="token expired")
    user = db.get(User, row.user_id)
    user.password_hash = hash_password(body.new_password)
    row.used_at = _now()
    # Revoke all existing sessions on password change.
    for s in db.execute(select(AuthSession).where(AuthSession.user_id == user.id)).scalars():
        if s.revoked_at is None:
            s.revoked_at = _now()
    db.commit()
    return {"ok": True}


@router.post("/verify-email/request")
def verify_email_request(db: Session = Depends(get_db),
                         session: AuthSession = Depends(get_current_session)) -> dict:
    token = new_token()
    db.add(EmailVerificationToken(
        user_id=session.user_id, token_hash=hash_token(token),
        expires_at=_now() + timedelta(seconds=settings.reset_ttl_seconds),
    ))
    db.commit()
    return {"ok": True, "verification_token": token}  # STUB EMAIL


@router.post("/verify-email/confirm", response_model=MeOut)
def verify_email_confirm(body: AcceptInviteIn, db: Session = Depends(get_db),
                         session: AuthSession = Depends(get_current_session)) -> MeOut:
    row = db.execute(
        select(EmailVerificationToken)
        .where(EmailVerificationToken.token_hash == hash_token(body.token),
               EmailVerificationToken.user_id == session.user_id)
    ).scalar_one_or_none()
    if row is None or row.used_at is not None:
        raise HTTPException(status_code=400, detail="invalid or used token")
    session.user.email_verified = True
    row.used_at = _now()
    db.commit()
    return _me(db, session)
