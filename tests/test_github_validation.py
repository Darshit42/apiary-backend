"""verify_pat against a mocked GitHub, covering the acceptance rule: only a
token that can READ the repo AND has WRITE access is accepted; invalid,
not-found, and read-only tokens are rejected with clear messages.
"""
from __future__ import annotations

import httpx
import pytest

from app.github import GitHubValidationError, verify_pat


def _client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def _repo_and_user(repo_status: int, push: bool):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/user"):
            return httpx.Response(200, json={"login": "octocat"})
        if repo_status != 200:
            return httpx.Response(repo_status, json={})
        return httpx.Response(200, json={"permissions": {"pull": True, "push": push}})
    return handler


def test_accepts_token_with_write_access():
    access = verify_pat("tok", "acme/widget", client=_client(_repo_and_user(200, push=True)))
    assert access.can_write is True
    assert access.login == "octocat"
    assert access.repo_slug == "acme/widget"


def test_rejects_read_only_token():
    with pytest.raises(GitHubValidationError, match="write access"):
        verify_pat("tok", "acme/widget", client=_client(_repo_and_user(200, push=False)))


def test_rejects_invalid_token():
    with pytest.raises(GitHubValidationError, match="invalid or expired"):
        verify_pat("tok", "acme/widget", client=_client(_repo_and_user(401, push=True)))


def test_rejects_repo_not_found():
    with pytest.raises(GitHubValidationError, match="not found"):
        verify_pat("tok", "acme/ghost", client=_client(_repo_and_user(404, push=True)))


def test_rejects_malformed_slug():
    with pytest.raises(GitHubValidationError, match="owner/name"):
        verify_pat("tok", "not-a-slug", client=_client(_repo_and_user(200, push=True)))
