"""Pydantic response models — the PRODUCT API contract (drives the OpenAPI spec
the frontend generates its client from). These are product DTOs, deliberately
decoupled from the engine's raw JSON shapes so the engine interface can evolve
without breaking the frontend contract.
"""
from __future__ import annotations

from typing import Any

from pydantic import BaseModel


class Agent(BaseModel):
    agent_id: str
    state: str
    current_issue: int | None = None
    last_heartbeat: str | None = None
    tokens_since_last_pr: int = 0
    nudges: int = 0


class QueueIssue(BaseModel):
    number: int
    title: str
    state: str
    url: str | None = None
    route: str | None = None
    decision_status: str | None = None
    low_confidence_review: int | None = None
    category: str | None = None
    confidence: float | None = None
    quarantined: int = 0
    quarantine_reason: str | None = None


class Decision(BaseModel):
    issue_number: int
    gates_passed: int
    tripped_gates: list[Any] | None = None
    category: str | None = None
    confidence: float | None = None
    confidence_inputs: dict[str, Any] | None = None
    route: str | None = None
    status: str
    reasons: list[Any] | None = None
    low_confidence_review: int | None = None
    classifier_version: str | None = None
    prompt_version: str | None = None
    superseded: int = 0
    decided_at: str | None = None


class Attempt(BaseModel):
    issue_number: int
    agent_id: str
    branch: str | None = None
    pr_url: str | None = None
    tests_passed: int | None = None
    tokens_used: int = 0
    cost_estimate: float = 0.0
    hit_token_cap: int = 0
    outcome: str
    created_at: str | None = None


class Metrics(BaseModel):
    # The dashboard's top strip — computed in the backend from engine data.
    resolved_zero_touch: int
    total_resolved: int
    zero_touch_rate: float | None
    cost_per_resolved_usd: float | None
    false_positive_rate: float | None
    # supporting counts for context
    fleet_routed: int
    escalated: int
    quarantined: int
    total_cost_usd: float


class Health(BaseModel):
    status: str
    product_db: bool
    engine_reachable: bool
    engine_contract_version: str | None = None
    detail: str | None = None


class WorkspaceContext(BaseModel):
    # Surfaced so the frontend knows which (stub) workspace/user it is viewing.
    workspace_id: str
    workspace_name: str
    user_email: str
