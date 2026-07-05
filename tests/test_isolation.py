"""THE Stage-1 acceptance bar: cross-org isolation is structural.

Seed two orgs; act as org A; org B's rows must NEVER come back — including
through naive unfiltered queries, bulk updates, lookups by another org's
primary key, and writes. Raw (unbound) sessions must be refused entirely for
org-owned tables.
"""
from __future__ import annotations

import pytest
from fastapi import HTTPException
from sqlalchemy import insert, select, text, update

from app.db import SessionLocal
from app.models import Org, Role, Setting, Workspace
from app.tenancy import (
    CrossOrgWriteError,
    RawOrgSQLError,
    UnscopedOrgQueryError,
    bind_org,
    require_role,
    unscoped_session,
)


def scoped(org_id):
    return bind_org(SessionLocal(), org_id)


# ---------------------------------------------------------------- reads

def test_naive_select_returns_only_own_org(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        rows = db.execute(select(Workspace)).scalars().all()  # no WHERE at all
        assert rows, "org A should see its own workspace"
        assert {w.org_id for w in rows} == {two_orgs.a.org.id}
        assert two_orgs.b.workspace.id not in {w.id for w in rows}


def test_lookup_by_other_orgs_primary_key_returns_nothing(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        leaked = db.execute(
            select(Workspace).where(Workspace.id == two_orgs.b.workspace.id)
        ).scalar_one_or_none()
        assert leaked is None
        assert db.get(Workspace, two_orgs.b.workspace.id) is None


def test_settings_are_isolated_too(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        rows = db.execute(select(Setting)).scalars().all()
        assert rows and all(s.org_id == two_orgs.a.org.id for s in rows)
        assert all(s.value.get("belongs_to") != "globex" for s in rows)


def test_symmetric_from_org_b(two_orgs):
    with scoped(two_orgs.b.org.id) as db:
        rows = db.execute(select(Workspace)).scalars().all()
        assert {w.org_id for w in rows} == {two_orgs.b.org.id}


# ---------------------------------------------------------------- writes

def test_bulk_update_cannot_touch_other_org(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        db.execute(update(Workspace).values(name="pwned"))  # unfiltered bulk update
        db.commit()
    with unscoped_session() as db:
        b_ws = db.get(Workspace, two_orgs.b.workspace.id)
        assert b_ws.name != "pwned", "bulk update from org A leaked into org B"
        a_ws = db.get(Workspace, two_orgs.a.workspace.id)
        assert a_ws.name == "pwned"


def test_insert_for_other_org_is_refused(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        db.add(Workspace(org_id=two_orgs.b.org.id, name="intruder", slug="intruder"))
        with pytest.raises(CrossOrgWriteError):
            db.flush()


def test_new_rows_are_auto_stamped_with_bound_org(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        ws = Workspace(name="stamped", slug="stamped")  # org_id deliberately unset
        db.add(ws)
        db.flush()
        assert ws.org_id == two_orgs.a.org.id
        db.rollback()


# ------------------------------------------------- known bypass vectors (attacks)

def test_relationship_traversal_from_unscoped_parent_is_filtered(two_orgs):
    # Org is deliberately not OrgScoped, so a scoped session CAN load org B's
    # Org row — but lazy-loading its workspaces must yield nothing.
    with scoped(two_orgs.a.org.id) as db:
        org_b = db.execute(select(Org).where(Org.id == two_orgs.b.org.id)).scalar_one()
        assert org_b.workspaces == []


def test_text_sql_on_org_tables_is_refused(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        with pytest.raises(RawOrgSQLError):
            db.execute(text("SELECT * FROM workspaces"))
    raw = SessionLocal()
    try:
        with pytest.raises(RawOrgSQLError):
            raw.execute(text("SELECT * FROM settings"))
        raw.execute(text("SELECT 1"))  # non-org SQL stays allowed (health check)
    finally:
        raw.close()


def test_core_table_select_is_refused(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        with pytest.raises(RawOrgSQLError):
            db.execute(select(Workspace.__table__.c.name))


def test_bulk_insert_statement_is_refused(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        with pytest.raises(CrossOrgWriteError):
            db.execute(insert(Workspace).values(
                org_id=two_orgs.b.org.id, name="intruder", slug="intruder"))


def test_bulk_update_cannot_move_rows_between_orgs(two_orgs):
    with scoped(two_orgs.a.org.id) as db:
        with pytest.raises(CrossOrgWriteError):
            db.execute(update(Workspace).values(org_id=two_orgs.b.org.id))


# ---------------------------------------------------------------- bypass guard

def test_raw_session_is_refused_for_org_data(two_orgs):
    db = SessionLocal()  # no org bound, no unscoped opt-in
    try:
        with pytest.raises(UnscopedOrgQueryError):
            db.execute(select(Workspace))
        with pytest.raises(UnscopedOrgQueryError):
            db.add(Workspace(org_id=two_orgs.a.org.id, name="x", slug="x"))
            db.flush()
    finally:
        db.close()


# ---------------------------------------------------------------- roles

def test_require_role_blocks_below_minimum(two_orgs):
    from app.tenancy import TenantContext

    def ctx(role: Role) -> TenantContext:
        return TenantContext(
            user_id=two_orgs.both_orgs_user.id, user_email=two_orgs.both_orgs_user.email,
            org_id=two_orgs.b.org.id, org_slug=two_orgs.b.org.slug,
            org_name=two_orgs.b.org.name, role=role,
        )

    check = require_role(Role.admin)
    with pytest.raises(HTTPException) as exc:
        check(ctx(Role.member))
    assert exc.value.status_code == 403
    assert check(ctx(Role.admin)).role is Role.admin
    assert check(ctx(Role.owner)).role is Role.owner
