"""Minimal GitHub REST calls for connect-time validation.

On connect we confirm the PAT can actually reach the repo AND has the write
access the engine needs (open PRs, push contents, manage issues). We reject
under-scoped or invalid tokens so we never store a credential that won't work.

The token is used in-memory only; it is never logged (errors quote the repo and
status, never the token).
"""
from __future__ import annotations

from dataclasses import dataclass

import httpx

from app.config import settings


class GitHubValidationError(Exception):
    """The PAT could not be validated for the requested repo (clear message)."""


@dataclass(frozen=True)
class RepoAccess:
    repo_slug: str
    login: str | None
    can_write: bool


def _headers(token: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def verify_pat(token: str, repo_slug: str, *, client: httpx.Client | None = None) -> RepoAccess:
    """Confirm `token` can read+write `repo_slug` ("owner/name"). Raise
    GitHubValidationError with an actionable message otherwise. `client` is an
    injection point for tests; callers use the default.
    """
    if "/" not in repo_slug or repo_slug.count("/") != 1 or not all(repo_slug.split("/")):
        raise GitHubValidationError("repo must be in 'owner/name' form")

    base = settings.github_api_url.rstrip("/")
    owns_client = client is None
    if owns_client:
        client = httpx.Client(timeout=settings.github_timeout_seconds)
    try:
        resp = client.get(f"{base}/repos/{repo_slug}", headers=_headers(token))
        who = client.get(f"{base}/user", headers=_headers(token))
    except httpx.HTTPError as exc:
        raise GitHubValidationError(f"could not reach GitHub: {exc}") from exc
    finally:
        if owns_client:
            client.close()

    if resp.status_code == 401:
        raise GitHubValidationError("token is invalid or expired")
    if resp.status_code == 404:
        raise GitHubValidationError(
            f"repo '{repo_slug}' not found, or the token cannot see it")
    if resp.status_code != 200:
        raise GitHubValidationError(
            f"unexpected GitHub response for '{repo_slug}' (HTTP {resp.status_code})")

    data = resp.json()
    perms = data.get("permissions") or {}
    can_write = bool(perms.get("push"))
    if not can_write:
        raise GitHubValidationError(
            f"token can read '{repo_slug}' but lacks write access "
            "(the engine needs contents/pull-requests/issues write)")

    login = who.json().get("login") if who.status_code == 200 else None
    return RepoAccess(repo_slug=repo_slug, login=login, can_write=True)


def verify_git_access(token: str, repo_slug: str) -> None:
    """Confirm the token can actually perform GIT operations on the repo — the
    real test of the Contents permission. The REST /repos check is NOT enough:
    for a repo you own it reports push=true from your OWNER role regardless of a
    fine-grained token's granted scopes, so a metadata-only token slips through.
    A `git ls-remote` with the token is the ground truth. Raises on failure.
    """
    import os
    import subprocess

    from app.executor.checkout import _auth_env

    try:
        proc = subprocess.run(
            ["git", "ls-remote", f"https://github.com/{repo_slug}", "HEAD"],
            env={**os.environ, **_auth_env(token)},
            capture_output=True, text=True, timeout=settings.github_timeout_seconds + 20,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise GitHubValidationError(f"could not reach the repo over git: {exc}") from exc
    if proc.returncode == 0:
        return
    err = proc.stderr.lower()
    if "not granted" in err:
        raise GitHubValidationError(
            f"the token cannot access code in '{repo_slug}'. A fine-grained PAT "
            "needs Repository permissions: Contents (Read and write), Pull requests "
            "(Read and write), and Issues (Read) — 'metadata only' is not enough. "
            "Re-create the token with those permissions and reconnect.")
    if "authentication failed" in err or "invalid" in err:
        raise GitHubValidationError("the token was rejected by git (invalid or expired)")
    raise GitHubValidationError(f"git could not access '{repo_slug}': {proc.stderr.strip()[:200]}")


def list_open_issues(token: str, repo_slug: str, limit: int = 10) -> list[dict]:
    """Open issues for a repo (excludes PRs). Used by the fleet scanner. Returns
    [{number, title, body}]. Token in memory only, never logged."""
    base = settings.github_api_url.rstrip("/")
    with httpx.Client(timeout=settings.github_timeout_seconds) as client:
        resp = client.get(f"{base}/repos/{repo_slug}/issues",
                          headers=_headers(token),
                          params={"state": "open", "per_page": limit})
    if resp.status_code != 200:
        raise GitHubValidationError(
            f"could not list issues for '{repo_slug}' (HTTP {resp.status_code})")
    out: list[dict] = []
    for it in resp.json():
        if "pull_request" in it:            # the issues API also returns PRs — skip them
            continue
        out.append({"number": it["number"], "title": it.get("title") or "",
                    "body": it.get("body") or ""})
    return out
