"""Product data model (Postgres). PRODUCT concerns ONLY.

Multi-tenant: `orgs` is the tenant boundary. Users are global identities that
join orgs through `memberships` (role is per-org). Org-owned tables inherit
`OrgScoped`, which both adds the org_id FK and marks the table for the
structural isolation layer in app/tenancy.py — every ORM query against an
OrgScoped model is automatically filtered to the session's bound org, and a
session with no bound org is refused. Engine operational data (issues/
decisions/attempts/fleet) is NOT modelled here; it is read live over the
export interface.
"""
from __future__ import annotations

import enum
import uuid
from datetime import datetime

from sqlalchemy import DateTime, Enum as SAEnum, ForeignKey, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, declared_attr, mapped_column, relationship

from app.db import Base


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class Role(str, enum.Enum):
    """Per-org role, carried on the membership (a user may be owner of one org
    and member of another).

    owner: full control incl. billing + delete org (billing enforced later)
    admin: manage workspaces/repos, approve PRs, invite members
    member: read-only dashboard access
    """

    owner = "owner"
    admin = "admin"
    member = "member"


# Rank for "at least this role" checks (see app.tenancy.require_role).
ROLE_RANK: dict[Role, int] = {Role.member: 0, Role.admin: 1, Role.owner: 2}


class OrgScoped:
    """Mixin marking a table as org-owned. Adds the org_id FK and enrolls the
    model in the tenancy layer's automatic filtering (app/tenancy.py). Every
    future per-org table must inherit this — that is what makes isolation
    structural rather than per-query discipline.
    """

    @declared_attr
    def org_id(cls) -> Mapped[uuid.UUID]:  # noqa: N805 — SQLAlchemy declared_attr
        return mapped_column(
            ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False, index=True
        )


class Org(Base):
    __tablename__ = "orgs"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # SEAM (Stage 5, billing): subscription/plan columns attach here.

    memberships: Mapped[list["Membership"]] = relationship(back_populates="org")
    workspaces: Mapped[list["Workspace"]] = relationship(back_populates="org")


class User(Base):
    """Global user identity. Org affiliation and role live on Membership."""

    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    # Filled by signup/login (Stage 2 auth). Argon2id hash; never plaintext.
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # Email verification is scaffolded/optional (settings.require_email_verification).
    email_verified: Mapped[bool] = mapped_column(default=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    memberships: Mapped[list["Membership"]] = relationship(back_populates="user")
    sessions: Mapped[list["AuthSession"]] = relationship(back_populates="user")


class Membership(Base):
    """User <-> org join with a per-org role. Deliberately NOT OrgScoped: it is
    the table the tenancy layer reads to decide which orgs a user may act in,
    so it must be queryable before an org context exists.
    """

    __tablename__ = "memberships"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[Role] = mapped_column(
        SAEnum(Role, name="membership_role", values_callable=lambda e: [m.value for m in e])
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("user_id", "org_id", name="uq_membership_user_org"),)

    user: Mapped[User] = relationship(back_populates="memberships")
    org: Mapped[Org] = relationship(back_populates="memberships")


class Workspace(OrgScoped, Base):
    __tablename__ = "workspaces"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(100))
    # The engine this workspace reads from (engine <-> backend seam). NULL means
    # "use the service default ENGINE_EXPORT_URL". SEAM (Stage 3): per-org
    # engine config attaches to the workspace via this org anchor.
    engine_export_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    # Stage 4a: the connected GitHub repo ("owner/name"), the credential used to
    # reach it, and the assigned preset fleet. All per-org (workspace is scoped).
    repo_slug: Mapped[str | None] = mapped_column(String(200), nullable=True)
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("credentials.id", ondelete="SET NULL", use_alter=True,
                   name="fk_workspace_credential"),
        nullable=True,
    )
    assigned_fleet_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("preset_fleets.id", ondelete="SET NULL"), nullable=True
    )
    # Stage 3: where fix jobs run. 'hosted' = our infra (ephemeral isolated
    # workspaces); 'runner' = a future client self-hosted runner (seam only).
    execution_mode: Mapped[str] = mapped_column(String(20), default="hosted",
                                                server_default="hosted")
    # The repo's default branch PRs target (validated on connect later; 'main' now).
    base_branch: Mapped[str] = mapped_column(String(200), default="main",
                                             server_default="main")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("org_id", "slug", name="uq_workspace_org_slug"),)

    org: Mapped[Org] = relationship(back_populates="workspaces")
    settings: Mapped[list["Setting"]] = relationship(back_populates="workspace")
    assigned_fleet: Mapped["PresetFleet | None"] = relationship()


class Setting(OrgScoped, Base):
    """Workspace settings. Carries a denormalized org_id (always equal to its
    workspace's org_id) so every org-owned row is filterable by org directly —
    uniform isolation now, row-level security later.
    """

    __tablename__ = "settings"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    key: Mapped[str] = mapped_column(String(100))
    value: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (UniqueConstraint("workspace_id", "key", name="uq_setting_workspace_key"),)

    workspace: Mapped[Workspace] = relationship(back_populates="settings")


class PresetFleet(Base):
    """Our catalog of preset fleet configurations (named, designed by us). GLOBAL
    and read-only — NOT org-owned; every org picks from the same list. The engine
    consumes `config` in Stage 3; here it is just the assignable definition.
    """

    __tablename__ = "preset_fleets"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    key: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(String(500))
    tier: Mapped[str] = mapped_column(String(30))  # e.g. starter / standard / max
    config: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class Credential(OrgScoped, Base):
    """A stored GitHub credential for a workspace, org/workspace-scoped. The token
    is encrypted at rest (`ciphertext`, app-level Fernet); the plaintext is never
    stored, returned, or logged. `provider_type` distinguishes 'pat' from a future
    'github_app' so the App seam can swap in without schema change.
    """

    __tablename__ = "credentials"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), unique=True
    )
    provider_type: Mapped[str] = mapped_column(String(20), default="pat")
    ciphertext: Mapped[str] = mapped_column(Text)          # Fernet-encrypted token
    last4: Mapped[str] = mapped_column(String(4))          # for masked display
    github_login: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ---------------------------------------------------------------------------
# Auth tables (Stage 2). None are OrgScoped: sessions span a user's orgs, and
# invites/reset/verification tokens must be lookupable before an org context
# exists. They live outside the org-isolation layer by design.
# ---------------------------------------------------------------------------

def _invite_role_column() -> Mapped[Role]:
    return mapped_column(
        SAEnum(Role, name="membership_role", values_callable=lambda e: [m.value for m in e],
               create_type=False)
    )


class AuthSession(Base):
    """Server-side session. The client holds only an opaque token (httpOnly
    cookie); we store its hash. `current_org_id` is the session's active org,
    switchable among the user's memberships. Forgery-proof: a tampered cookie
    hashes to no row.
    """

    __tablename__ = "sessions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    current_org_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("orgs.id", ondelete="SET NULL"), nullable=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    user: Mapped[User] = relationship(back_populates="sessions")


class Invite(Base):
    """Pending invite of an email to an org at a role. Accepted at signup (or by
    an existing user), which creates the membership.
    """

    __tablename__ = "invites"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("orgs.id", ondelete="CASCADE"), index=True
    )
    email: Mapped[str] = mapped_column(String(320), index=True)
    role: Mapped[Role] = _invite_role_column()
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PasswordResetToken(Base):
    __tablename__ = "password_reset_tokens"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class EmailVerificationToken(Base):
    """Scaffolded (settings.require_email_verification gates enforcement)."""

    __tablename__ = "email_verification_tokens"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


# ---------------------------------------------------------------------------
# Engine per-org state (Stage 3). OrgScoped, so it rides the Stage-1 isolation
# layer — NOT a parallel store. issues = scanned work items; jobs = the record
# of a fix run. Jobs persist METADATA ONLY (changed paths, diff stat, outcome,
# PR url) — never the diff content or client code (the hosted confidentiality
# stance: client code is transient, destroyed after each job).
# ---------------------------------------------------------------------------

class Issue(OrgScoped, Base):
    __tablename__ = "issues"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    number: Mapped[int] = mapped_column()                      # GitHub issue number
    title: Mapped[str] = mapped_column(String(500))
    repo_slug: Mapped[str] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(20), default="open", server_default="open")
    # Best-effort predicted file areas (drives the sparse checkout).
    predicted_paths: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    # classify verdict: 'fleet' (auto-fixable) | 'escalate' (needs human) | NULL (unclassified)
    route: Mapped[str | None] = mapped_column(String(20), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (UniqueConstraint("workspace_id", "number", name="uq_issue_workspace_number"),)


class Job(OrgScoped, Base):
    """One fix-run record. status walks pending -> running -> (succeeded via
    pr_opened | vetoed | failed). Metadata only; no client code persisted.
    """

    __tablename__ = "jobs"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspaces.id", ondelete="CASCADE"))
    issue_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("issues.id", ondelete="CASCADE"), index=True)
    execution_mode: Mapped[str] = mapped_column(String(20), default="hosted")
    status: Mapped[str] = mapped_column(String(20), default="pending", server_default="pending")
    # outcome of the execution: fixed | no_fix | test_failed | error (set by executor);
    # then the control-plane verdict may override to 'vetoed'.
    outcome: Mapped[str | None] = mapped_column(String(20), nullable=True)
    tests_passed: Mapped[bool | None] = mapped_column(nullable=True)
    files_changed: Mapped[list] = mapped_column(JSONB, default=list, server_default="[]")
    lines_added: Mapped[int] = mapped_column(default=0, server_default="0")
    lines_removed: Mapped[int] = mapped_column(default=0, server_default="0")
    tokens: Mapped[int] = mapped_column(default=0, server_default="0")
    cost: Mapped[float] = mapped_column(default=0.0, server_default="0")
    veto_reason: Mapped[str | None] = mapped_column(String(300), nullable=True)
    pr_url: Mapped[str | None] = mapped_column(String(500), nullable=True)
    error: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
