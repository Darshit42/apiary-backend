"""Credential provider seam (App-ready).

Callers that need a usable GitHub token for a workspace ask
`provider_for_workspace(...)` and call `.get_token()` — they never know or care
whether the token is a decrypted stored PAT or (Stage 4b) a freshly minted
GitHub App installation token. Swapping PAT -> App means adding an
`AppInstallationProvider` and a branch in the factory; no caller changes.

Resolution goes through the org-scoped session, so a workspace/credential from
another org simply resolves to None — isolation is inherited, not re-implemented.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy.orm import Session

from app import crypto
from app.models import Credential, Workspace


class CredentialProvider(Protocol):
    provider_type: str

    def get_token(self) -> str:
        """Return a usable GitHub token (decrypted in memory; never stored)."""
        ...


@dataclass
class PatProvider:
    """Serves the stored, encrypted personal access token."""

    provider_type = "pat"
    credential: Credential

    def get_token(self) -> str:
        return crypto.decrypt(self.credential.ciphertext)


def provider_for_workspace(db: Session, workspace: Workspace) -> CredentialProvider | None:
    """The credential provider bound to this workspace, or None if unconnected.
    `db` must be the org-scoped session, so cross-org lookups return None.
    """
    if workspace.credential_id is None:
        return None
    cred = db.get(Credential, workspace.credential_id)
    if cred is None:
        return None
    if cred.provider_type == "pat":
        return PatProvider(credential=cred)
    if cred.provider_type == "github_app":
        # Stage 4b: mint an installation token here. Seam reserved, not built.
        raise NotImplementedError("github_app credentials arrive in Stage 4b")
    raise ValueError(f"unknown credential provider_type: {cred.provider_type!r}")


def masked_status(cred: Credential | None) -> dict:
    """Safe-to-return connection status. NEVER includes the token."""
    if cred is None:
        return {"connected": False, "provider_type": None, "last4": None, "github_login": None}
    return {
        "connected": True,
        "provider_type": cred.provider_type,
        "last4": cred.last4,
        "github_login": cred.github_login,
    }
