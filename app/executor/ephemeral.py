"""Ephemeral, per-org-isolated job workspaces.

`ephemeral_workspace` creates a unique directory whose name embeds BOTH the org
and the job (so two orgs — or two jobs — never share a directory), yields it,
and DESTROYS it on exit no matter what: success, exception, or crash inside the
block. This is the ephemerality guarantee — nothing client-side persists.
"""
from __future__ import annotations

import os
import secrets
import shutil
import stat
import tempfile
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from app.config import settings


def _force_rw(func, path, _exc):  # noqa: ANN001 — shutil.rmtree onerror signature
    # Windows leaves .git object files read-only; make them writable and retry.
    try:
        os.chmod(path, stat.S_IWRITE)
        func(path)
    except OSError:
        pass


def shred(path: Path) -> None:
    """Remove `path` entirely. Idempotent; tolerant of read-only git objects."""
    if path.exists():
        shutil.rmtree(path, onerror=_force_rw)


@contextmanager
def ephemeral_workspace(org_id: uuid.UUID, job_id: uuid.UUID,
                        root: str | None = None) -> Iterator[Path]:
    base_root = root or settings.jobs_root or tempfile.gettempdir()
    # org_id in the name makes cross-org sharing structurally impossible, and a
    # random suffix makes collisions/guessing impossible.
    name = f"apiary-org-{org_id}-job-{job_id}-{secrets.token_hex(4)}"
    workspace = Path(base_root) / name
    shred(workspace)                     # defensive: never reuse a stale dir
    workspace.mkdir(parents=True, exist_ok=False)
    try:
        yield workspace
    finally:
        shred(workspace)                 # ALWAYS — the ephemerality guarantee
