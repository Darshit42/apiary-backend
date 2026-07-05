"""API-level tenancy, now over REAL sessions (Stage 2). Identity is established
by logging in through /api/v1/auth/login; the session cookie carries it. Every
org-gating property proven under the dev-header stub must still hold: a client
cannot forge the acting org through any request channel, and cannot switch to
an org it is not a member of.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.main import app

CTX = "/api/v1/context"
SWITCH = "/api/v1/auth/switch-org"

anon = TestClient(app)  # no session


def test_unauthenticated_context_is_401(two_orgs):
    assert TestClient(app).get(CTX).status_code == 401


def test_context_scopes_workspace_to_acting_org(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    body = c.get(CTX).json()
    assert body["org_slug"] == two_orgs.a.org.slug
    assert body["workspace_id"] == str(two_orgs.a.workspace.id)
    assert body["role"] == "owner"


def test_dual_user_defaults_to_first_org(two_orgs, login):
    c = login(two_orgs.both_orgs_user.email)
    body = c.get(CTX).json()
    # earliest membership is org A (admin)
    assert body["org_slug"] == two_orgs.a.org.slug
    assert body["role"] == "admin"


def test_switch_to_member_org_reschopes(two_orgs, login):
    c = login(two_orgs.both_orgs_user.email)
    r = c.post(SWITCH, json={"org_id": str(two_orgs.b.org.id)})
    assert r.status_code == 200
    body = c.get(CTX).json()
    assert body["org_slug"] == two_orgs.b.org.slug
    assert body["workspace_id"] == str(two_orgs.b.workspace.id)
    assert body["role"] == "member"


def test_switch_to_non_member_org_is_forbidden(two_orgs, login):
    # owner belongs to org A only; cannot switch into org B.
    c = login(two_orgs.a.owner.email)
    r = c.post(SWITCH, json={"org_id": str(two_orgs.b.org.id)})
    assert r.status_code == 403
    # and the active org is unchanged
    assert c.get(CTX).json()["org_slug"] == two_orgs.a.org.slug


# --------------------------- attacks: forge the acting org via the request ----
# With sessions the acting org lives in the session (server-side). A client
# injecting an org id through query/body/header must be ignored entirely.

def test_query_param_org_id_is_ignored(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    r = c.get(f"{CTX}?org_id={two_orgs.b.org.id}")
    assert r.status_code == 200
    assert r.json()["org_id"] == str(two_orgs.a.org.id)


def test_query_param_workspace_id_cannot_select_foreign_workspace(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    r = c.get(f"{CTX}?workspace_id={two_orgs.b.workspace.id}")
    assert r.json()["workspace_id"] != str(two_orgs.b.workspace.id)


def test_body_org_id_is_ignored(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    r = c.request("GET", CTX, json={"org_id": str(two_orgs.b.org.id)})
    assert r.status_code == 200
    assert r.json()["org_id"] == str(two_orgs.a.org.id)


def test_rogue_org_headers_are_ignored(two_orgs, login):
    c = login(two_orgs.a.owner.email)
    r = c.get(CTX, headers={
        "X-Org-Id": str(two_orgs.b.org.id),
        "Org-Id": str(two_orgs.b.org.id),
        "X-Tenant": two_orgs.b.org.slug,
        "X-Dev-User-Email": two_orgs.b.owner.email,   # the retired stub header
        "X-Dev-Org-Slug": two_orgs.b.org.slug,
    })
    assert r.status_code == 200
    assert r.json()["org_id"] == str(two_orgs.a.org.id)  # session wins, headers ignored


def test_retired_dev_header_grants_nothing(two_orgs):
    # The old stub header must no longer authenticate anyone.
    r = TestClient(app).get(CTX, headers={"X-Dev-User-Email": two_orgs.a.owner.email})
    assert r.status_code == 401
