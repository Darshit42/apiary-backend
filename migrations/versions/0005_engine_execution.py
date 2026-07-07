"""stage 3: workspace execution_mode/base_branch + org-scoped issues & jobs

Adds the per-org engine-state tables (issues, jobs) — OrgScoped, so they ride
the Stage-1 isolation layer. Jobs store metadata only (changed paths, diff stat,
outcome, PR url), never client code. Additive + reversible.

Revision ID: 0005_engine_execution
Revises: 0004_repos_fleets_credentials
Create Date: 2026-07-07
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0005_engine_execution"
down_revision = "0004_repos_fleets_credentials"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("workspaces", sa.Column("execution_mode", sa.String(20),
                                          nullable=False, server_default="hosted"))
    op.add_column("workspaces", sa.Column("base_branch", sa.String(200),
                                          nullable=False, server_default="main"))

    op.create_table(
        "issues",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("number", sa.Integer, nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("repo_slug", sa.String(200), nullable=False),
        sa.Column("state", sa.String(20), nullable=False, server_default="open"),
        sa.Column("predicted_paths", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("route", sa.String(20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.UniqueConstraint("workspace_id", "number", name="uq_issue_workspace_number"),
    )
    op.create_index("ix_issues_org_id", "issues", ["org_id"])

    op.create_table(
        "jobs",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("org_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("orgs.id", ondelete="CASCADE"), nullable=False),
        sa.Column("workspace_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False),
        sa.Column("issue_id", postgresql.UUID(as_uuid=True),
                  sa.ForeignKey("issues.id", ondelete="CASCADE"), nullable=False),
        sa.Column("execution_mode", sa.String(20), nullable=False, server_default="hosted"),
        sa.Column("status", sa.String(20), nullable=False, server_default="pending"),
        sa.Column("outcome", sa.String(20), nullable=True),
        sa.Column("tests_passed", sa.Boolean, nullable=True),
        sa.Column("files_changed", postgresql.JSONB, nullable=False, server_default="[]"),
        sa.Column("lines_added", sa.Integer, nullable=False, server_default="0"),
        sa.Column("lines_removed", sa.Integer, nullable=False, server_default="0"),
        sa.Column("tokens", sa.Integer, nullable=False, server_default="0"),
        sa.Column("cost", sa.Float, nullable=False, server_default="0"),
        sa.Column("veto_reason", sa.String(300), nullable=True),
        sa.Column("pr_url", sa.String(500), nullable=True),
        sa.Column("error", sa.String(1000), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_jobs_org_id", "jobs", ["org_id"])
    op.create_index("ix_jobs_issue_id", "jobs", ["issue_id"])


def downgrade() -> None:
    op.drop_index("ix_jobs_issue_id", table_name="jobs")
    op.drop_index("ix_jobs_org_id", table_name="jobs")
    op.drop_table("jobs")
    op.drop_index("ix_issues_org_id", table_name="issues")
    op.drop_table("issues")
    op.drop_column("workspaces", "base_branch")
    op.drop_column("workspaces", "execution_mode")
