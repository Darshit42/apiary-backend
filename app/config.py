"""Backend configuration — all from the environment, no committed secrets."""
from __future__ import annotations

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Product database (this service's OWN Postgres). Product tables only.
    database_url: str = "postgresql+psycopg://apiary:apiary@localhost:5432/apiary_backend"

    # The engine's read-only export interface (engine <-> backend seam).
    engine_export_url: str = "http://127.0.0.1:8787"
    engine_contract_version: str = "1"
    engine_timeout_seconds: float = 5.0

    # Frontend dev origin for CORS.
    frontend_origin: str = "http://localhost:5173"

    # Dev seed identity. The seed gives this user a password so you can log in
    # to the local dashboard immediately after seeding.
    # Note: a real (non-reserved) TLD so it passes EmailStr validation at login.
    dev_user_email: str = "dev@apiary.dev"
    dev_user_password: str = "devpassword"

    # --- Auth / sessions (Stage 2) ---
    # Opaque server-side session tokens in an httpOnly cookie (see app/auth.py).
    session_cookie_name: str = "apiary_session"
    session_cookie_secure: bool = True   # Secure flag; browsers allow it on localhost
    session_cookie_samesite: str = "lax"
    session_ttl_seconds: int = 60 * 60 * 24 * 14   # 14 days
    # Login rate limit: max failed attempts per email within the window -> 429.
    login_rate_limit: int = 5
    login_rate_window_seconds: int = 300
    # Invites / reset / verification token lifetimes.
    invite_ttl_seconds: int = 60 * 60 * 24 * 7
    reset_ttl_seconds: int = 60 * 60
    # Email verification is scaffolded but optional: when False, unverified users
    # can still log in (the flag/columns exist for when a mail provider lands).
    require_email_verification: bool = False

    # --- Credentials / GitHub (Stage 4a) ---
    # Fernet key for encrypting stored PATs at rest. MUST be set from the
    # environment in production (CREDENTIAL_ENCRYPTION_KEY). The committed value
    # below is a DEV-ONLY fallback so local/test works out of the box; it is not
    # a secret and must never be used in a real deployment.
    credential_encryption_key: str = "sxkI6pLZDlKDGz94BPpEBqLVGUnPP4H9vTaK3ueix6I="
    # GitHub REST base (override to point validation at a stub in tests).
    github_api_url: str = "https://api.github.com"
    github_timeout_seconds: float = 8.0

    # --- Hosted executor (Stage 3) ---
    # Root under which per-job ephemeral workspaces are created and destroyed.
    # Empty -> a system temp dir. Each job gets a unique per-org subdir here.
    jobs_root: str = ""
    git_timeout_seconds: float = 120.0
    # Cap on agent + test run time per job (seconds).
    job_timeout_seconds: float = 300.0
    # Default test command a job runs inside the checkout (overridable per fleet).
    default_test_command: tuple[str, ...] = ("python", "-m", "pytest", "-q")
    # Max issues a single "Start Fleet" run scans/dispatches (bounds cost).
    fleet_max_issues_per_run: int = 5
    # Protected paths: a diff touching any of these is vetoed by the enforcer.
    protected_paths: tuple[str, ...] = (
        ".github/", ".git/", "Dockerfile", "docker-compose", ".env",
        "infra/", "deploy/", "terraform/", "*.pem", "*.key", "secrets",
    )

    # A periodic engine cycle older than this (seconds) is considered stale ->
    # "the loop has stalled" (the thing you most need to see on an unattended run).
    cycle_stale_seconds: int = 600
    # Rate-limit is "healthy" while remaining stays above this fraction of the cap.
    rate_healthy_fraction: float = 0.2


settings = Settings()
