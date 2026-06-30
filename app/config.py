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

    # Dev-only stub identity. Auth is a later stage.
    dev_user_email: str = "dev@apiary.local"


settings = Settings()
