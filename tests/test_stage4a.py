"""Stage 4a adversarial bar: repo/credential/fleet isolation across orgs,
credential encryption at rest, and role enforcement on connect/assign.

Identity is real (login); GitHub validation is stubbed so tests don't hit the
network — the point here is the storage/isolation/role logic, not GitHub.
"""
from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select, text

import app.routers.workspaces as wr
from app import crypto
from app.db import SessionLocal
from app.github import GitHubValidationError, RepoAccess
from app.models import Credential, Workspace
from app.tenancy import bind_org, unscoped_session

WS = "/api/v1/workspaces"


@pytest.fixture()
def stub_github(monkeypatch):
    """Make verify_pat succeed (login=octocat) without hitting GitHub."""
    def _ok(token: str, repo_slug: str) -> RepoAccess:
        return RepoAccess(repo_slug=repo_slug, login="octocat", can_write=True)
    monkeypatch.setattr(wr, "verify_pat", _ok)
    monkeypatch.setattr(wr, "verify_git_access", lambda token, repo_slug: None)
    return _ok


# ---------------------------------------------------- cross-org isolation (API)

def test_org_a_lists_only_its_own_workspace_and_repo(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    rows = c.get(WS).json()
    slugs = {w["repo_slug"] for w in rows}
    assert two_orgs.a.repo_slug in slugs
    assert two_orgs.b.repo_slug not in slugs
    assert all(w["id"] != str(two_orgs.b.workspace.id) for w in rows)


def test_org_a_cannot_fetch_org_bs_workspace_by_id(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    r = c.get(f"{WS}/{two_orgs.b.workspace.id}")
    assert r.status_code == 404  # scoped session -> not found, never another org


def test_org_a_cannot_connect_repo_on_org_bs_workspace(two_orgs, login, stub_github):
    c = login(two_orgs.a.owner.email)
    r = c.post(f"{WS}/{two_orgs.b.workspace.id}/connect-repo",
               json={"repo_slug": "evil/repo", "pat": "github_pat_attacker"})
    assert r.status_code == 404
    # org B's stored credential is untouched
    with unscoped_session() as db:
        cred = db.get(Credential, two_orgs.b.credential.id)
        assert crypto.decrypt(cred.ciphertext) == two_orgs.b.pat_plaintext


def test_org_a_cannot_assign_fleet_on_org_bs_workspace(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    fleet_id = c.get("/api/v1/fleets").json()[0]["id"]
    r = c.post(f"{WS}/{two_orgs.b.workspace.id}/assign-fleet", json={"fleet_id": fleet_id})
    assert r.status_code == 404


def test_scoped_session_cannot_read_other_orgs_credential(two_orgs):
    # Direct data-layer check: bound to org A, org B's credential is invisible.
    with bind_org(SessionLocal(), two_orgs.a.org.id) as db:
        assert db.get(Credential, two_orgs.b.credential.id) is None
        rows = db.execute(select(Credential)).scalars().all()
        assert all(cr.org_id == two_orgs.a.org.id for cr in rows)


# ---------------------------------------------------- credential encryption

def test_pat_is_encrypted_at_rest_not_plaintext(two_orgs):
    pat = two_orgs.a.pat_plaintext
    with unscoped_session() as db:
        row = db.execute(
            text("SELECT ciphertext, last4, github_login FROM credentials WHERE id=:i"),
            {"i": two_orgs.a.credential.id},
        ).first()
        # Raw token appears in NO column of the stored row...
        assert all(pat not in str(col) for col in row)
        # ...but the ciphertext round-trips back to it.
        assert crypto.decrypt(row[0]) == pat
        assert row[1] == pat[-4:]  # only last-4 kept for display


def test_connect_response_never_returns_raw_token(two_orgs, login, stub_github):
    c = login(two_orgs.a.owner.email)
    pat = "github_pat_freshsecret_TAIL9999"
    r = c.post(f"{WS}/{two_orgs.a.workspace.id}/connect-repo",
               json={"repo_slug": "acme/new", "pat": pat})
    assert r.status_code == 200
    assert pat not in r.text
    body = r.json()
    assert body["connection"]["last4"] == "9999"
    assert body["connection"]["connected"] is True
    # and it really was stored encrypted
    with unscoped_session() as db:
        cred = db.execute(
            select(Credential).where(Credential.workspace_id == two_orgs.a.workspace.id)
        ).scalar_one()
        assert crypto.decrypt(cred.ciphertext) == pat


# ---------------------------------------------------- role enforcement

def test_member_cannot_connect_repo(two_orgs, login, stub_github):
    # dual user is a *member* of org B.
    c = login(two_orgs.both_orgs_user.email)
    c.post("/api/v1/auth/switch-org", json={"org_id": str(two_orgs.b.org.id)})
    r = c.post(f"{WS}/{two_orgs.b.workspace.id}/connect-repo",
               json={"repo_slug": "b/repo", "pat": "github_pat_member"})
    assert r.status_code == 403


def test_member_cannot_assign_fleet(two_orgs, login):
    c = login(two_orgs.both_orgs_user.email)
    c.post("/api/v1/auth/switch-org", json={"org_id": str(two_orgs.b.org.id)})
    fleet_id = c.get("/api/v1/fleets").json()[0]["id"]
    r = c.post(f"{WS}/{two_orgs.b.workspace.id}/assign-fleet", json={"fleet_id": fleet_id})
    assert r.status_code == 403


def test_admin_can_connect_and_assign(two_orgs, login, stub_github):
    # dual user is *admin* of org A (default active org).
    c = login(two_orgs.both_orgs_user.email)
    wid = str(two_orgs.a.workspace.id)
    r1 = c.post(f"{WS}/{wid}/connect-repo",
                json={"repo_slug": "acme/thing", "pat": "github_pat_admin_XXXX"})
    assert r1.status_code == 200
    fleet_id = c.get("/api/v1/fleets").json()[2]["id"]
    r2 = c.post(f"{WS}/{wid}/assign-fleet", json={"fleet_id": fleet_id})
    assert r2.status_code == 200
    assert r2.json()["assigned_fleet"]["key"] == "max"


# ---------------------------------------------------- validation rejects bad PAT

def test_invalid_pat_is_rejected_and_not_stored(two_orgs, login, monkeypatch):
    def _fail(token: str, repo_slug: str):
        raise GitHubValidationError("token is invalid or expired")
    monkeypatch.setattr(wr, "verify_pat", _fail)
    c = login(two_orgs.a.owner.email)
    # point at a fresh workspace with no prior credential to be sure nothing lands
    with unscoped_session() as db:
        ws = Workspace(org_id=two_orgs.a.org.id, name="fresh", slug="fresh")
        db.add(ws)
        db.commit()
        wid = str(ws.id)
    r = c.post(f"{WS}/{wid}/connect-repo",
               json={"repo_slug": "acme/x", "pat": "github_pat_bad"})
    assert r.status_code == 422
    assert "invalid" in r.json()["detail"]
    with unscoped_session() as db:
        assert db.execute(
            select(Credential).where(Credential.workspace_id == uuid.UUID(wid))
        ).scalar_one_or_none() is None
