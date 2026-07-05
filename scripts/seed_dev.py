"""Seed a dev org/user/membership/workspace. Idempotent.

Uses the tenancy layer's explicit unscoped session — seeding crosses org
boundaries by design. The workspace points at the engine export URL from
settings, which is how the product maps a tenant to its engine. Run after
migrations:

    python -m scripts.seed_dev
"""
from __future__ import annotations

from sqlalchemy import select

from app.config import settings
from app.models import Membership, Org, Role, User, Workspace
from app.tenancy import unscoped_session


def main() -> None:
    with unscoped_session() as db:
        org = db.execute(select(Org).where(Org.slug == "dev")).scalar_one_or_none()
        if org is None:
            org = Org(name="Dev Org", slug="dev")
            db.add(org)
            db.flush()
        user = db.execute(
            select(User).where(User.email == settings.dev_user_email)
        ).scalar_one_or_none()
        if user is None:
            user = User(email=settings.dev_user_email, name="Dev User")
            db.add(user)
            db.flush()
        if not db.execute(
            select(Membership).where(Membership.user_id == user.id,
                                     Membership.org_id == org.id)
        ).scalar_one_or_none():
            db.add(Membership(user_id=user.id, org_id=org.id, role=Role.owner))
        ws = db.execute(
            select(Workspace).where(Workspace.org_id == org.id, Workspace.slug == "default")
        ).scalar_one_or_none()
        if ws is None:
            db.add(Workspace(org_id=org.id, name="Default Workspace", slug="default",
                             engine_export_url=settings.engine_export_url))
        db.commit()
        print("seeded dev org/user/membership/workspace")


if __name__ == "__main__":
    main()
