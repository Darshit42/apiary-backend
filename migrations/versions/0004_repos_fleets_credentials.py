"""stage 4a: preset_fleets catalog, credentials, workspace repo/fleet/credential

Additive + reversible. preset_fleets is a global read-only catalog (seeded here
with 3 presets). credentials holds encrypted PATs, org/workspace-scoped.
workspaces gains repo_slug, credential_id, assigned_fleet_id.

The workspaces.credential_id -> credentials.id FK is added AFTER credentials
exists (and credentials.workspace_id -> workspaces.id already resolves), so the
two-way link has no ordering problem.

Revision ID: 0004_repos_fleets_credentials
Revises: 0003_auth
Create Date: 2026-07-05
"""
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0004_repos_fleets_credentials"
down_revision = "0003_auth"
branch_labels = None
depends_on = None

# Fixed IDs so the catalog is stable across environments and referenceable.
PRESETS = [
    ("11111111-1111-1111-1111-111111111111", "starter", "Starter Swarm",
     "A single cautious agent: conservative gates, one PR at a time. Good for "
     "trying Apiary on a low-traffic repo.", "starter",
     {"max_agents": 1, "concurrency": 1, "route_bias": "conservative"}),
    ("22222222-2222-2222-2222-222222222222", "standard", "Standard Hive",
     "A balanced fleet of three agents with standard gating — the default for an "
     "active repo.", "standard",
     {"max_agents": 3, "concurrency": 3, "route_bias": "balanced"}),
    ("33333333-3333-3333-3333-333333333333", "max", "Max Throughput",
     "A large fleet (six agents) tuned for throughput on a busy backlog.", "max",
     {"max_agents": 6, "concurrency": 6, "route_bias": "aggressive"}),
]


def upgrade() -> None:
    op.create_table(
        "preset_fleets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("key", sa.String(50), nullable=False, unique=True),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("description", sa.String(500), nullable=False),
        sa.Column("tier", sa.String(30), nullable=False),
        sa.Column("config", postgresql.JSONB, nullable=False, server_default="{}"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    presets = sa.table(
        "preset_fleets",
        sa.column("id", postgresql.UUID(as_uuid=True)),
        sa.column("key", sa.String), sa.column("name", sa.String),
        sa.column("description", sa.String), sa.column("tier", sa.String),
        sa.column("config", postgresql.JSONB),
    )
    op.bulk_insert(presets, [
        {"id": uuid.UUID(pid), "key": k, "name": n, "description": d, "tier": t, "config": c}
        for pid, k, n, d, t, c in PRESETS
    ])

    op.create_table(
        "credentials",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False, unique=True),
        sa.Column("provider_type", sa.String(20), nullable=False, server_default="pat"),
        sa.Column("ciphertext", sa.Text, nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("github_login", sa.String(200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_credentials_org_id", "credentials", ["org_id"])

    op.add_column("workspaces", sa.Column("repo_slug", sa.String(200), nullable=True))
    op.add_column("workspaces",
                  sa.Column("credential_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("workspaces",
                  sa.Column("assigned_fleet_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key("fk_workspace_credential", "workspaces", "credentials",
                          ["credential_id"], ["id"], ondelete="SET NULL")
    op.create_foreign_key("fk_workspace_assigned_fleet", "workspaces", "preset_fleets",
                          ["assigned_fleet_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    op.drop_constraint("fk_workspace_assigned_fleet", "workspaces", type_="foreignkey")
    op.drop_constraint("fk_workspace_credential", "workspaces", type_="foreignkey")
    op.drop_column("workspaces", "assigned_fleet_id")
    op.drop_column("workspaces", "credential_id")
    op.drop_column("workspaces", "repo_slug")
    op.drop_index("ix_credentials_org_id", table_name="credentials")
    op.drop_table("credentials")
    op.drop_table("preset_fleets")
