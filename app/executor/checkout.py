"""Sparse, shallow, partial checkout — size-independent, credential-safe.

Size independence: `--filter=blob:none` (partial clone) + `--depth 1` (shallow) +
sparse-checkout of only the predicted paths. Blobs for files outside the slice
are never materialized, so a 5 GB repo costs the same as a 5 MB one.

Credential safety: the token is injected via GIT_CONFIG_* ENVIRONMENT variables
(http.extraheader), NOT via a token-in-URL and NOT via `git config`. So it is
applied to every git invocation in the subprocess (including lazy partial-clone
fetches) yet is NEVER written to .git/config or anywhere on the workspace disk.
It is also never logged (we never echo the env).
"""
from __future__ import annotations

import base64
import subprocess
from pathlib import Path

from app.config import settings


class CheckoutError(RuntimeError):
    pass


def _auth_env(token: str | None) -> dict[str, str]:
    """Env that carries the GitHub token to git without touching disk, and that
    DISABLES interactive prompts + the credential manager. Critical on Windows:
    if auth is rejected, git otherwise launches the GUI Git Credential Manager,
    which holds the subprocess pipe open and hangs the clone indefinitely (even
    past the subprocess timeout). With no helper, a bad/under-scoped token fails
    fast and cleanly, so the job is marked failed instead of orphaned.
    """
    configs: list[tuple[str, str]] = [("credential.helper", "")]  # disable all helpers
    if token:
        b64 = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        configs.append(("http.extraheader", f"AUTHORIZATION: basic {b64}"))
    env = {
        "GIT_TERMINAL_PROMPT": "0",
        "GCM_INTERACTIVE": "Never",
        "GIT_CONFIG_COUNT": str(len(configs)),
    }
    for i, (key, value) in enumerate(configs):
        env[f"GIT_CONFIG_KEY_{i}"] = key
        env[f"GIT_CONFIG_VALUE_{i}"] = value
    return env


def _git(args: list[str], cwd: Path | None, token: str | None) -> str:
    import os
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        env={**os.environ, **_auth_env(token)},
        stdin=subprocess.DEVNULL,   # never block waiting on stdin (belt-and-suspenders)
        capture_output=True, text=True, timeout=settings.git_timeout_seconds,
    )
    if proc.returncode != 0:
        # Never include env/token; stderr from git is safe (auth is in the header).
        raise CheckoutError(f"git {args[0]} failed: {proc.stderr.strip()[:400]}")
    return proc.stdout


def _sparse_patterns(paths: list[str]) -> list[str]:
    """Cone-mode DIRECTORY list from predicted paths.

    Cone mode always includes top-level files (the configs a test command needs:
    pyproject.toml, package.json, …), so root-level file paths contribute nothing.
    A path under a directory contributes that directory; a bare directory name
    contributes itself. Everything else in the repo stays sliced out.
    """
    dirs: set[str] = set()
    for raw in paths:
        p = raw.strip().lstrip("/")
        if not p:
            continue
        last = p.rsplit("/", 1)[-1]
        if "/" in p:
            dirs.add(p.rsplit("/", 1)[0] if "." in last else p)
        elif "." not in last:
            dirs.add(p)          # bare top-level directory
        # else: a top-level file -> auto-included by cone mode, add nothing
    return sorted(dirs)


def sparse_checkout(dest: Path, remote_url: str, base_branch: str,
                    paths: list[str], token: str | None) -> None:
    """Materialize only `paths` of `remote_url`@`base_branch` into `dest`."""
    # --filter=blob:none + --depth 1 avoid downloading history/blobs outside the
    # slice. core.autocrlf=false at CLONE time so the initial checkout keeps LF
    # bytes — a diff generated here then applies cleanly in the PR opener's fresh
    # checkout. With predicted paths we start sparse (--sparse = root files only)
    # and expand; with NONE we do a full shallow checkout so the agent can explore.
    patterns = _sparse_patterns(paths)
    clone = ["clone", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
             "--filter=blob:none", "--depth", "1", "--single-branch",
             "--branch", base_branch]
    if paths:
        clone.append("--sparse")
    clone += [remote_url, str(dest)]
    _git(clone, cwd=None, token=token)
    if patterns:
        _git(["sparse-checkout", "set", *patterns], cwd=dest, token=token)
    # Identity for the commit the agent's fix will produce.
    _git(["config", "user.email", "fleet@apiary.dev"], cwd=dest, token=None)
    _git(["config", "user.name", "Apiary Fleet"], cwd=dest, token=None)


def reset_to_baseline(dest: Path) -> None:
    """Discard the agent's changes to get back to the pristine base commit, so the
    gate can be run on the unchanged repo. Keeps ignored files (e.g. node_modules)
    so a prior install is reused."""
    _git(["reset", "--hard", "HEAD"], cwd=dest, token=None)   # revert tracked files
    _git(["clean", "-fd"], cwd=dest, token=None)              # drop new untracked (not ignored)


def working_tree_files(dest: Path) -> list[str]:
    """Files actually materialized ON DISK (excludes .git), i.e. the real slice.

    NB: `git ls-files` lists the INDEX (which sparse-checkout keeps complete);
    the slice guarantee is about the working tree on disk, so we walk the fs.
    """
    files: list[str] = []
    for p in dest.rglob("*"):
        if p.is_file() and ".git" not in p.relative_to(dest).parts:
            files.append(p.relative_to(dest).as_posix())
    return sorted(files)


def diff_and_stat(dest: Path) -> tuple[str, list[str], int, int]:
    """Return (unified_diff, changed_paths, lines_added, lines_removed) for the
    working-tree changes the agent produced. Untracked files are staged first so
    new files appear in the diff.
    """
    # --sparse: stage EVERYTHING the agent touched, even paths it created outside
    # the sparse slice, so the control-plane enforcer sees (and can veto) them.
    _git(["add", "--sparse", "-A"], cwd=dest, token=None)
    diff = _git(["diff", "--cached"], cwd=dest, token=None)
    names = _git(["diff", "--cached", "--name-only"], cwd=dest, token=None)
    changed = [n for n in names.splitlines() if n]
    added = removed = 0
    numstat = _git(["diff", "--cached", "--numstat"], cwd=dest, token=None)
    for line in numstat.splitlines():
        parts = line.split("\t")
        if len(parts) == 3:
            a, r = parts[0], parts[1]
            added += int(a) if a.isdigit() else 0
            removed += int(r) if r.isdigit() else 0
    return diff, changed, added, removed
