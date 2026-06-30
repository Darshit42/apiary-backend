"""Seed a single dev org/user/workspace (read-only dashboard slice).

Idempotent. The workspace points at the engine export URL from settings, which is
how the product maps a tenant to its engine. Run after migrations:

    python -m scripts.seed_dev
"""
from __future__ import annotations

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import Org, User, Workspace


def main() -> None:
    db = SessionLocal()
    try:
        org = db.execute(select(Org).where(Org.slug == "dev")).scalar_one_or_none()
        if org is None:
            org = Org(name="Dev Org", slug="dev")
            db.add(org)
            db.flush()
        if not db.execute(select(User).where(User.email == settings.dev_user_email)).scalar_one_or_none():
            db.add(User(org_id=org.id, email=settings.dev_user_email, name="Dev User"))
        ws = db.execute(
            select(Workspace).where(Workspace.org_id == org.id, Workspace.slug == "default")
        ).scalar_one_or_none()
        if ws is None:
            db.add(Workspace(org_id=org.id, name="Default Workspace", slug="default",
                             engine_export_url=settings.engine_export_url))
        db.commit()
        print("seeded dev org/user/workspace")
    finally:
        db.close()


if __name__ == "__main__":
    main()
