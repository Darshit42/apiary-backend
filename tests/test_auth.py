"""Auth-mechanics attacks (distinct from org-gating): a session cannot be
forged or tampered into another identity; bad/absent/expired credentials are
rejected; login is rate-limited; hashing is real.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app import ratelimit
from app.config import settings
from app.main import app
from app.models import AuthSession, User
from app.security import hash_token, verify_password
from app.tenancy import unscoped_session
from tests.conftest import TEST_PASSWORD

COOKIE = settings.session_cookie_name
CTX = "/api/v1/context"
ME = "/api/v1/auth/me"
LOGIN = "/api/v1/auth/login"


# --------------------------------------------------------- no / bad session

def test_protected_route_without_session_is_401(two_orgs):
    assert TestClient(app).get(ME).status_code == 401
    assert TestClient(app).get(CTX).status_code == 401
    # a dashboard data route is protected too (it flows through the org session)
    assert TestClient(app).get("/api/v1/fleet").status_code == 401


def test_forged_cookie_is_rejected(two_orgs):
    c = TestClient(app)
    c.cookies.set(COOKIE, "not-a-real-token-" + "a" * 40)
    assert c.get(ME).status_code == 401
    assert c.get(CTX).status_code == 401


def test_tampered_cookie_cannot_become_another_user(two_orgs, login):
    victim = login(two_orgs.a.owner.email)
    stolen = victim.cookies.get(COOKIE)
    # Flip characters in the token -> hashes to no session row.
    tampered = ("z" if stolen[0] != "z" else "y") + stolen[1:]
    attacker = TestClient(app)
    attacker.cookies.set(COOKIE, tampered)
    assert attacker.get(ME).status_code == 401


def test_expired_session_is_rejected(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    assert c.get(ME).status_code == 200
    token = c.cookies.get(COOKIE)
    with unscoped_session() as db:
        row = db.execute(
            select(AuthSession).where(AuthSession.token_hash == hash_token(token))
        ).scalar_one()
        row.expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    assert c.get(ME).status_code == 401


def test_revoked_session_is_rejected(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    c.post("/api/v1/auth/logout")
    assert c.get(ME).status_code == 401


# --------------------------------------------------------- passwords

def test_wrong_password_is_rejected(two_orgs):
    r = TestClient(app).post(LOGIN, json={"email": two_orgs.a.owner.email,
                                          "password": "wrong-password"})
    assert r.status_code == 401
    assert COOKIE not in r.cookies


def test_unknown_email_is_rejected_same_as_wrong_password(two_orgs):
    r = TestClient(app).post(LOGIN, json={"email": "ghost@example.com",
                                          "password": "whatever123"})
    assert r.status_code == 401


def test_password_is_hashed_not_plaintext(two_orgs):
    with unscoped_session() as db:
        u = db.execute(
            select(User).where(User.email == two_orgs.a.owner.email)
        ).scalar_one()
        assert u.password_hash and TEST_PASSWORD not in u.password_hash
        assert u.password_hash.startswith("$argon2")
        assert verify_password(u.password_hash, TEST_PASSWORD)
        assert not verify_password(u.password_hash, "nope")


# --------------------------------------------------------- rate limiting

def test_login_is_rate_limited(two_orgs):
    ratelimit.clear()
    c = TestClient(app)
    email = two_orgs.a.owner.email
    for _ in range(settings.login_rate_limit):
        assert c.post(LOGIN, json={"email": email, "password": "bad"}).status_code == 401
    # next attempt is blocked even though ...
    assert c.post(LOGIN, json={"email": email, "password": "bad"}).status_code == 429
    # ... the correct password would otherwise work — still blocked while hot.
    assert c.post(LOGIN, json={"email": email, "password": TEST_PASSWORD}).status_code == 429
    ratelimit.clear()


def test_rate_limit_counts_only_failures(two_orgs, login):
    ratelimit.clear()
    # A successful login among failures does not trip the limiter.
    c = TestClient(app)
    email = two_orgs.a.owner.email
    for _ in range(settings.login_rate_limit - 1):
        c.post(LOGIN, json={"email": email, "password": "bad"})
    r = c.post(LOGIN, json={"email": email, "password": TEST_PASSWORD})
    assert r.status_code == 200  # success clears the counter
    ratelimit.clear()


# --------------------------------------------------------- signup / roles

def test_public_signup_creates_org_as_owner(two_orgs):
    c = TestClient(app)
    email = f"founder-{uuid.uuid4().hex[:8]}@example.com"
    r = c.post("/api/v1/auth/signup", json={"email": email, "password": "password123"})
    assert r.status_code == 200
    body = r.json()
    assert len(body["memberships"]) == 1
    assert body["memberships"][0]["role"] == "owner"
    with unscoped_session() as db:
        db.execute(delete(User).where(User.email == email))
        db.commit()


def test_member_cannot_invite(two_orgs, login):
    # dual user is a *member* of org B -> switch there, then invite is 403.
    c = login(two_orgs.both_orgs_user.email)
    c.post("/api/v1/auth/switch-org", json={"org_id": str(two_orgs.b.org.id)})
    r = c.post("/api/v1/auth/invites", json={"email": "x@example.com", "role": "member"})
    assert r.status_code == 403


def test_admin_can_invite(two_orgs, login):
    # dual user is *admin* of org A (default active org) -> invite allowed.
    c = login(two_orgs.both_orgs_user.email)
    r = c.post("/api/v1/auth/invites", json={"email": "x@example.com", "role": "member"})
    assert r.status_code == 200
    assert r.json()["token"]
