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


# --------------------------- attacks: forge the acting org via the request ----
# The acting org is resolved from the membership-gated header ONLY. Any org id a
# client injects through some OTHER channel (query, body, rogue header) must be
# ignored — the session stays pinned to the user's own org, so it cannot be a
# lever to reach another tenant's rows.

def _own_org_owner_headers(two_orgs):
    # owner belongs to org A only.
    return {"X-Dev-User-Email": two_orgs.a.owner.email}


def test_query_param_org_id_is_ignored(two_orgs):
    r = client.get(f"{CTX}?org_id={two_orgs.b.org.id}", headers=_own_org_owner_headers(two_orgs))
    assert r.status_code == 200
    assert r.json()["org_id"] == str(two_orgs.a.org.id)  # still A, not the injected B


def test_query_param_workspace_id_cannot_select_foreign_workspace(two_orgs):
    r = client.get(f"{CTX}?workspace_id={two_orgs.b.workspace.id}",
                   headers=_own_org_owner_headers(two_orgs))
    assert r.status_code == 200
    assert r.json()["workspace_id"] != str(two_orgs.b.workspace.id)


def test_body_org_id_is_ignored(two_orgs):
    # /context is a GET; a body must not influence org resolution regardless.
    r = client.request("GET", CTX, headers=_own_org_owner_headers(two_orgs),
                       json={"org_id": str(two_orgs.b.org.id)})
    assert r.status_code == 200
    assert r.json()["org_id"] == str(two_orgs.a.org.id)


def test_rogue_org_headers_are_ignored(two_orgs):
    r = client.get(CTX, headers={
        **_own_org_owner_headers(two_orgs),
        "X-Org-Id": str(two_orgs.b.org.id),
        "Org-Id": str(two_orgs.b.org.id),
        "X-Tenant": two_orgs.b.org.slug,
    })
    assert r.status_code == 200
    assert r.json()["org_id"] == str(two_orgs.a.org.id)


def test_nonexistent_org_slug_is_forbidden(two_orgs):
    r = client.get(CTX, headers={**_own_org_owner_headers(two_orgs),
                                 "X-Dev-Org-Slug": "does-not-exist"})
    assert r.status_code == 403


def test_switch_to_member_org_is_allowed(two_orgs):
    # Positive control: the gate is membership, not blanket denial. The dual-org
    # user CAN switch to B (they are a member) and gets re-scoped there.
    r = client.get(CTX, headers={"X-Dev-User-Email": two_orgs.both_orgs_user.email,
                                 "X-Dev-Org-Slug": two_orgs.b.org.slug})
    assert r.status_code == 200
    assert r.json()["org_slug"] == two_orgs.b.org.slug
    assert r.json()["role"] == "member"
