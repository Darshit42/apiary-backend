"""Structural tenant isolation. THE single org-scoped data-access layer.

How it works
------------
1. `get_tenant_context` resolves the acting user + current org for a request.
   This is the ONE auth seam: identity comes from the verified session
   (app.auth.get_current_session); the org is the session's active org,
   validated against the user's memberships. Only this input changed in Stage
   2 (from an unverified header to a real session) — the gate did not.
2. `get_org_db` yields a Session bound to that org (session.info carries the
   org_id). Routes get org-owned data through this dependency.
3. Two global Session event listeners make the isolation structural:
   - every ORM SELECT/UPDATE/DELETE touching an `OrgScoped` model is rewritten
     with `WHERE org_id = <bound org>` (with_loader_criteria), so a route
     physically cannot fetch another org's rows — even a naive
     `select(Workspace)` with no filter;
   - a session with NO bound org that touches an OrgScoped model raises
     UnscopedOrgQueryError, so holding a raw `get_db` session does not bypass
     the layer. Flushes are guarded the same way, and new org-owned rows are
     auto-stamped with the bound org (a write into another org raises).

Seeds/migrations/tests that legitimately need to cross orgs must say so
explicitly via `unscoped_session()`.
"""
from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache

from fastapi import Depends, HTTPException
from sqlalchemy import event, select
from sqlalchemy.orm import ORMExecuteState, Session, with_loader_criteria
from sqlalchemy.sql.elements import TextClause
from sqlalchemy.sql.util import find_tables

from app.auth import get_current_session
from app.db import SessionLocal, get_db
from app.models import ROLE_RANK, AuthSession, Membership, Org, OrgScoped, Role

_ORG_ID_KEY = "tenancy_org_id"
_ALLOW_UNSCOPED_KEY = "tenancy_allow_unscoped"


class UnscopedOrgQueryError(RuntimeError):
    """An org-owned table was queried through a session with no bound org."""


class RawOrgSQLError(RuntimeError):
    """An org-owned table was touched via text()/Core SQL, which the layer
    cannot filter. Org data must go through ORM entities (or, for seeds/admin
    tooling, an explicit unscoped_session()).
    """


class CrossOrgWriteError(RuntimeError):
    """An org-owned row was written with an org_id other than the bound org."""


# --------------------------------------------------------------------------
# Request context (the Stage 2 auth seam — swap internals here, nowhere else)
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class TenantContext:
    user_id: uuid.UUID
    user_email: str
    org_id: uuid.UUID
    org_slug: str
    org_name: str
    role: Role


def get_tenant_context(
    session: AuthSession = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> TenantContext:
    """Resolve the acting user and current org.

    IDENTITY now comes from the verified session (app.auth.get_current_session)
    — Stage 2 swapped this ONE input from the old, unverified X-Dev-User-Email
    header to a real session. The org-gating below is UNCHANGED: the session's
    active org is validated against the user's memberships via the same join,
    and absent a valid active org the earliest membership is used. Unlike the
    old client-supplied header, current_org_id is server-set only through the
    membership-gated switch-org endpoint, so it is never an injection lever.
    """
    user = session.user

    q = (
        select(Membership, Org)
        .join(Org, Membership.org_id == Org.id)
        .where(Membership.user_id == user.id)
    )
    row = None
    if session.current_org_id is not None:
        # Validate the active org is (still) a membership; else fall back.
        row = db.execute(q.where(Org.id == session.current_org_id)).first()
    if row is None:
        row = db.execute(q.order_by(Membership.created_at)).first()
    if row is None:
        raise HTTPException(status_code=403, detail="user belongs to no org")
    membership, org = row
    return TenantContext(
        user_id=user.id, user_email=user.email,
        org_id=org.id, org_slug=org.slug, org_name=org.name, role=membership.role,
    )


# --------------------------------------------------------------------------
# The org-scoped session — the only sanctioned path to org-owned data
# --------------------------------------------------------------------------

def get_org_db(ctx: TenantContext = Depends(get_tenant_context)) -> Iterator[Session]:
    """Yield a Session bound to the request's org. Every ORM query it runs
    against an OrgScoped model is auto-filtered to that org by the listeners
    below; writes are auto-stamped and cross-org writes refused.
    """
    db = SessionLocal()
    db.info[_ORG_ID_KEY] = ctx.org_id
    try:
        yield db
    finally:
        db.close()


@contextmanager
def unscoped_session() -> Iterator[Session]:
    """Explicit escape hatch for seeds/admin/tests that must cross orgs.
    Never hand this to request code.
    """
    db = SessionLocal()
    db.info[_ALLOW_UNSCOPED_KEY] = True
    try:
        yield db
    finally:
        db.close()


def bind_org(db: Session, org_id: uuid.UUID) -> Session:
    """Bind an existing session to an org (test/tooling helper)."""
    db.info[_ORG_ID_KEY] = org_id
    db.info.pop(_ALLOW_UNSCOPED_KEY, None)
    return db


# --------------------------------------------------------------------------
# Role gate (model-level helper; real per-route enforcement lands with the
# routes of later stages)
# --------------------------------------------------------------------------

def require_role(minimum: Role):
    """Dependency factory: require the acting user's role in the current org
    to be at least `minimum`. Usage: Depends(require_role(Role.admin)).
    """

    def _check(ctx: TenantContext = Depends(get_tenant_context)) -> TenantContext:
        if ROLE_RANK[ctx.role] < ROLE_RANK[minimum]:
            raise HTTPException(
                status_code=403,
                detail=f"requires role >= {minimum.value} (you are {ctx.role.value})",
            )
        return ctx

    return _check


# --------------------------------------------------------------------------
# Global enforcement listeners (registered on the Session class: they apply
# to every session in the process — that is what makes bypass hard)
# --------------------------------------------------------------------------

def _touches_org_scoped(state: ORMExecuteState) -> bool:
    return any(issubclass(m.class_, OrgScoped) for m in state.all_mappers)


@lru_cache(maxsize=1)
def _org_table_names() -> frozenset[str]:
    from app.db import Base  # deferred: registry fully populated by first use

    return frozenset(
        m.local_table.name for m in Base.registry.mappers if issubclass(m.class_, OrgScoped)
    )


def _raw_sql_touches_org_tables(statement) -> bool:  # noqa: ANN001
    """Detect text()/Core statements that reach org-owned tables — the layer
    cannot rewrite those with the org filter, so they must be refused.
    """
    if isinstance(statement, TextClause):
        # Conservative word-boundary scan. False positives just mean "use the
        # ORM"; false negatives are impossible for real references, since any
        # SQL touching a table names it.
        pattern = r"\b(" + "|".join(re.escape(t) for t in _org_table_names()) + r")\b"
        return re.search(pattern, statement.text, re.IGNORECASE) is not None
    try:
        tables = find_tables(statement, check_columns=True)
    except Exception:  # noqa: BLE001 — unknown statement shape: fail closed
        return True
    return any(t.name in _org_table_names() for t in tables)


def _update_sets_org_id(statement) -> bool:  # noqa: ANN001
    """True if a bulk UPDATE assigns org_id — that would 'donate' rows into
    another org's view, so it is refused on org-bound sessions.
    (`_values` is private API; if unreadable, fail closed.)
    """
    values = getattr(statement, "_values", None)
    if values is None:
        return False
    try:
        return any(getattr(col, "name", str(col)) == "org_id" for col in values)
    except Exception:  # noqa: BLE001
        return True


def _refuse_unscoped(session: Session, action: str) -> None:
    raise UnscopedOrgQueryError(
        f"org-owned data {action} through a session with no bound org; use the "
        "get_org_db dependency (or unscoped_session() for seeds/admin tooling)"
    )


@event.listens_for(Session, "do_orm_execute")
def _enforce_org_scope(state: ORMExecuteState) -> None:
    info = state.session.info
    if info.get(_ALLOW_UNSCOPED_KEY):
        return
    org_id = info.get(_ORG_ID_KEY)

    if not _touches_org_scoped(state):
        # No ORM mapper involved — but text()/Core SQL can still name org
        # tables, and the layer cannot filter those. Refuse on ANY session
        # that hasn't opted out: scoped sessions must use ORM entities, and
        # raw sessions must not see org data at all.
        if _raw_sql_touches_org_tables(state.statement):
            raise RawOrgSQLError(
                "org-owned tables reached via text()/Core SQL, which the tenancy "
                "layer cannot filter; query them as ORM entities through get_org_db "
                "(or use unscoped_session() for seeds/admin tooling)"
            )
        return

    if org_id is None:
        _refuse_unscoped(state.session, "queried")

    if state.is_insert:
        # Bulk INSERT statements skip the flush guard's stamping/checks;
        # org-owned rows must be created via session.add() so before_flush
        # can stamp and verify the org.
        raise CrossOrgWriteError(
            "bulk INSERT into an org-owned table; create rows with session.add() "
            "so the tenancy layer can stamp and verify org_id"
        )
    if state.is_update and _update_sets_org_id(state.statement):
        raise CrossOrgWriteError(
            "bulk UPDATE assigning org_id on an org-bound session; rows cannot "
            "be moved between orgs through the scoped layer"
        )
    if state.is_select and state.is_column_load:
        # Attribute refresh of a row this session already legitimately loaded
        # (scoped criteria gated it on the way in).
        return
    # NOTE: relationship loads are NOT skipped — a non-scoped parent (e.g. Org)
    # can lazy-load org-owned children, so the filter must apply there too.
    state.statement = state.statement.options(
        with_loader_criteria(OrgScoped, lambda cls: cls.org_id == org_id, include_aliases=True)
    )


@event.listens_for(Session, "before_flush")
def _enforce_org_writes(session: Session, flush_context, instances) -> None:  # noqa: ANN001
    touched = [
        obj for obj in list(session.new) + list(session.dirty) + list(session.deleted)
        if isinstance(obj, OrgScoped)
    ]
    if not touched:
        return
    org_id = session.info.get(_ORG_ID_KEY)
    if org_id is None:
        if session.info.get(_ALLOW_UNSCOPED_KEY):
            return
        raise UnscopedOrgQueryError(
            "org-owned data written through a session with no bound org; use the "
            "get_org_db dependency (or unscoped_session() for seeds/admin tooling)"
        )
    for obj in touched:
        if obj.org_id is None:
            obj.org_id = org_id  # auto-stamp new rows with the bound org
        elif obj.org_id != org_id:
            raise CrossOrgWriteError(
                f"attempted to write {type(obj).__name__} for org {obj.org_id} "
                f"through a session bound to org {org_id}"
            )
