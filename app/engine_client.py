"""Thin client for the engine's read-only export interface.

This is the ONLY way the backend reads engine state. It speaks HTTP/JSON to the
engine export server (`apiary export`) and never imports or queries the engine's
SQLite schema. Each workspace may point at a different engine via its
`engine_export_url`; absent that, the service default is used.
"""
from __future__ import annotations

import httpx

from app.config import settings


class EngineUnavailable(Exception):
    """Raised when the engine export interface cannot be reached or errors."""


class EngineClient:
    def __init__(self, base_url: str | None = None, timeout: float | None = None):
        self.base_url = (base_url or settings.engine_export_url).rstrip("/")
        self.timeout = timeout or settings.engine_timeout_seconds

    def _get(self, path: str) -> dict:
        url = f"{self.base_url}{path}"
        try:
            resp = httpx.get(url, timeout=self.timeout)
            resp.raise_for_status()
            return resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise EngineUnavailable(f"engine export {url}: {exc}") from exc

    # --- contract endpoints (see engine docs/engine-interface.md) -----------
    def health(self) -> dict:
        return self._get("/v1/health")

    def fleet(self) -> list[dict]:
        return self._get("/v1/fleet").get("agents", [])

    def queue(self) -> list[dict]:
        return self._get("/v1/queue").get("issues", [])

    def decisions(self) -> list[dict]:
        return self._get("/v1/decisions").get("decisions", [])

    def attempts(self) -> list[dict]:
        return self._get("/v1/attempts").get("attempts", [])

    def cost(self) -> dict:
        return self._get("/v1/cost")

    def events(self) -> list[dict]:
        return self._get("/v1/events").get("events", [])

    def rate(self) -> list[dict]:
        return self._get("/v1/rate").get("samples", [])
