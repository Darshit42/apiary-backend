"""API-level tenancy: the dev-header stub resolves user+org, and the routers'
workspace resolution (through the org-scoped session) only ever surfaces the
acting org's workspace.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)
CTX = "/api/v1/context"


def test_context_scopes_workspace_to_acting_org(two_orgs):
    r = client.get(CTX, headers={
        "X-Dev-User-Email": two_orgs.both_orgs_user.email,
        "X-Dev-Org-Slug": two_orgs.a.org.slug,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["org_slug"] == two_orgs.a.org.slug
    assert body["workspace_id"] == str(two_orgs.a.workspace.id)
    assert body["role"] == "admin"


def test_same_user_switching_org_switches_workspace(two_orgs):
    r = client.get(CTX, headers={
        "X-Dev-User-Email": two_orgs.both_orgs_user.email,
        "X-Dev-Org-Slug": two_orgs.b.org.slug,
    })
    assert r.status_code == 200
    body = r.json()
    assert body["workspace_id"] == str(two_orgs.b.workspace.id)
    assert body["workspace_id"] != str(two_orgs.a.workspace.id)
    assert body["role"] == "member"


def test_non_member_is_forbidden_from_org(two_orgs):
    r = client.get(CTX, headers={
        "X-Dev-User-Email": two_orgs.a.owner.email,  # only belongs to org A
        "X-Dev-Org-Slug": two_orgs.b.org.slug,
    })
    assert r.status_code == 403


def test_unknown_user_is_unauthorized(two_orgs):
    r = client.get(CTX, headers={"X-Dev-User-Email": "nobody@nowhere.test"})
    assert r.status_code == 401
