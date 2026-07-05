"""org tenancy: memberships + per-org roles, global users, org_id on settings

Users become global identities (org affiliation moves to the memberships
join, role becomes per-org). Settings gain a denormalized org_id so every
org-owned table is directly filterable by tenant. Existing dev rows are
backfilled: each user's old (org_id, role) pair becomes a membership; each
setting inherits its workspace's org.

Additive + reversible: downgrade restores users.org_id/role from each user's
earliest membership and drops the new structures. (Only lossy if a user was
given multiple memberships while upgraded — impossible for pre-upgrade data.)

Revision ID: 0002_org_tenancy
Revises: 0001_init_product
Create Date: 2026-07-05
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002_org_tenancy"
down_revision = "0001_init_product"
branch_labels = None
depends_on = None

role_enum = postgresql.ENUM("owner", "admin", "member", name="membership_role",
                            create_type=False)


def upgrade() -> None:
    # Stage 2 (auth) seam: credentials column, filled by signup later.
    op.add_column("users", sa.Column("password_hash", sa.String(255), nullable=True))

    role_enum.create(op.get_bind(), checkfirst=True)
    op.create_table(
        "memberships",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("user_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("org_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", role_enum, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "org_id", name="uq_membership_user_org"),
    )
    op.create_index("ix_memberships_user_id", "memberships", ["user_id"])
    op.create_index("ix_memberships_org_id", "memberships", ["org_id"])

    # Backfill: each user's old direct org/role pair becomes a membership.
    op.execute(
        """
        INSERT INTO memberships (id, user_id, org_id, role, created_at)
        SELECT gen_random_uuid(), u.id, u.org_id,
               (CASE WHEN u.role IN ('owner', 'admin', 'member')
                     THEN u.role ELSE 'member' END)::membership_role,
               now()
        FROM users u
        WHERE u.org_id IS NOT NULL
        """
    )

    # settings: denormalized tenant key, backfilled from the owning workspace.
    op.add_column("settings", sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.execute(
        "UPDATE settings s SET org_id = w.org_id FROM workspaces w WHERE s.workspace_id = w.id"
    )
    op.alter_column("settings", "org_id", nullable=False)
    op.create_foreign_key("fk_settings_org_id_orgs", "settings", "orgs",
                          ["org_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_settings_org_id", "settings", ["org_id"])
    op.create_index("ix_workspaces_org_id", "workspaces", ["org_id"])

    # Users are now global identities; org/role live on memberships.
    op.drop_column("users", "role")
    op.drop_column("users", "org_id")


def downgrade() -> None:
    op.add_column("users", sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.add_column("users",
                  sa.Column("role", sa.String(50), server_default="owner", nullable=True))
    # Restore each user's direct org/role from their earliest membership.
    op.execute(
        """
        UPDATE users u SET org_id = m.org_id, role = m.role::text
        FROM (SELECT DISTINCT ON (user_id) user_id, org_id, role
              FROM memberships ORDER BY user_id, created_at) m
        WHERE m.user_id = u.id
        """
    )
    # Users with no membership must still satisfy the 0001 NOT NULL: attach them
    # to the oldest org, creating a default org if none exists at all.
    op.execute(
        """
        INSERT INTO orgs (id, name, slug)
        SELECT gen_random_uuid(), 'Default Org', 'default'
        WHERE EXISTS (SELECT 1 FROM users WHERE org_id IS NULL)
          AND NOT EXISTS (SELECT 1 FROM orgs)
        """
    )
    op.execute(
        """
        UPDATE users SET org_id = (SELECT id FROM orgs ORDER BY created_at LIMIT 1)
        WHERE org_id IS NULL
        """
    )
    op.execute("UPDATE users SET role = 'owner' WHERE role IS NULL")
    op.alter_column("users", "org_id", nullable=False)
    op.alter_column("users", "role", nullable=False)
    op.create_foreign_key("users_org_id_fkey", "users", "orgs",
                          ["org_id"], ["id"], ondelete="CASCADE")

    op.drop_index("ix_workspaces_org_id", table_name="workspaces")
    op.drop_index("ix_settings_org_id", table_name="settings")
    op.drop_constraint("fk_settings_org_id_orgs", "settings", type_="foreignkey")
    op.drop_column("settings", "org_id")
    op.drop_index("ix_memberships_org_id", table_name="memberships")
    op.drop_index("ix_memberships_user_id", table_name="memberships")
    op.drop_table("memberships")
    role_enum.drop(op.get_bind(), checkfirst=True)
    op.drop_column("users", "password_hash")
