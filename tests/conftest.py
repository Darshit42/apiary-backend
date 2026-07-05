"""Isolation-test fixtures: two fully populated orgs against the real local
Postgres (the same DB migrations run against — the point is to prove the
layer against the actual engine + schema, not SQLite approximations).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import delete

from app.config import settings
from app.models import Membership, Org, Role, Setting, User, Workspace
from app.security import hash_password
from app.tenancy import unscoped_session

# The test client speaks http, so Secure cookies would not be echoed back.
# Disable the Secure flag for tests only (production keeps it on).
settings.session_cookie_secure = False

# Shared password for fixture users so API tests can log them in for real.
TEST_PASSWORD = "correct horse battery staple"


@dataclass
class OrgFixture:
    org: Org
    owner: User
    workspace: Workspace
    setting: Setting


@dataclass
class TwoOrgs:
    a: OrgFixture
    b: OrgFixture
    both_orgs_user: User  # member of A (admin) and B (member)


def _mk_org(db, tag: str, suffix: str) -> OrgFixture:
    org = Org(name=f"{tag} Inc", slug=f"{tag}-{suffix}")
    db.add(org)
    db.flush()
    owner = User(email=f"owner@{tag}-{suffix}.example.com", name=f"{tag} owner",
                 password_hash=hash_password(TEST_PASSWORD), email_verified=True)
    db.add(owner)
    db.flush()
    db.add(Membership(user_id=owner.id, org_id=org.id, role=Role.owner))
    ws = Workspace(org_id=org.id, name=f"{tag} workspace", slug="main")
    db.add(ws)
    db.flush()
    setting = Setting(org_id=org.id, workspace_id=ws.id, key="secret",
                      value={"belongs_to": tag})
    db.add(setting)
    db.flush()
    return OrgFixture(org=org, owner=owner, workspace=ws, setting=setting)


@pytest.fixture()
def two_orgs():
    suffix = uuid.uuid4().hex[:8]
    with unscoped_session() as db:
        a = _mk_org(db, "acme", suffix)
        b = _mk_org(db, "globex", suffix)
        dual = User(email=f"dual@{suffix}.example.com", name="Dual User",
                    password_hash=hash_password(TEST_PASSWORD), email_verified=True)
        db.add(dual)
        db.flush()
        db.add(Membership(user_id=dual.id, org_id=a.org.id, role=Role.admin))
        db.add(Membership(user_id=dual.id, org_id=b.org.id, role=Role.member))
        db.commit()
        # Detach with keys loaded so tests can use ids after the session closes.
        fixture = TwoOrgs(a=a, b=b, both_orgs_user=dual)
        db.expunge_all()
    yield fixture
    with unscoped_session() as db:
        # Orgs cascade to memberships/workspaces/settings/invites; users global.
        db.execute(delete(Org).where(Org.id.in_([a.org.id, b.org.id])))
        db.execute(delete(User).where(User.id.in_([a.owner.id, b.owner.id, dual.id])))
        db.commit()


@pytest.fixture()
def login():
    """Return a factory that logs a fixture user in via the real /login endpoint
    and hands back a TestClient carrying the resulting session cookie — the
    tests establish identity by authenticating, not by trusting a header.
    """
    from fastapi.testclient import TestClient

    from app import ratelimit
    from app.main import app

    ratelimit.clear()
    clients: list[TestClient] = []

    def _login(email: str, password: str = TEST_PASSWORD) -> TestClient:
        c = TestClient(app)
        r = c.post("/api/v1/auth/login", json={"email": email, "password": password})
        assert r.status_code == 200, f"login failed: {r.status_code} {r.text}"
        clients.append(c)
        return c

    yield _login
    for c in clients:
        c.close()
