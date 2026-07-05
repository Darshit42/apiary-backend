"""Isolation-test fixtures: two fully populated orgs against the real local
Postgres (the same DB migrations run against — the point is to prove the
layer against the actual engine + schema, not SQLite approximations).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass

import pytest
from sqlalchemy import delete

from app.models import Membership, Org, Role, Setting, User, Workspace
from app.tenancy import unscoped_session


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
    owner = User(email=f"owner@{tag}-{suffix}.test", name=f"{tag} owner")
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
        dual = User(email=f"dual@{suffix}.test", name="Dual User")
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
        # Orgs cascade to memberships/workspaces/settings; users are global.
        db.execute(delete(Org).where(Org.id.in_([a.org.id, b.org.id])))
        db.execute(delete(User).where(User.id.in_([a.owner.id, b.owner.id, dual.id])))
        db.commit()
