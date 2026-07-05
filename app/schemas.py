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
    # Coordination (beads): set when this issue is deferred because its predicted
    # area overlaps an in-flight claim. Advisory scheduling state, not a gate.
    blocked_reason: str | None = None
    overlap_skips: int = 0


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
    # Of issues the FLEET took, fraction resolved hands-off (no human). Denominator
    # is fleet_routed, not all issues.
    zero_touch_rate: float | None

    # Two cost-per-resolved numbers (denominator = total_resolved for both):
    #  - fully_loaded: ALL spend incl. classify cost of escalated issues (pricing).
    #  - fleet_marginal: fleet-attributable spend only (efficiency).
    fully_loaded_cost_per_resolved_usd: float | None
    fleet_marginal_cost_per_resolved_usd: float | None

    # Lower-bound "fleet issues that needed a human": fleet-routed issues that ended
    # quarantined (token-cap/stuck/blocked or misjudged). Rejected-after-PR is NOT
    # modelled yet, so this UNDER-counts true classifier false positives.
    fleet_needs_human_rate: float | None

    # supporting counts / transparency
    fleet_routed: int
    escalated: int
    quarantined: int
    total_cost_usd: float
    fleet_cost_usd: float
    # Accumulation over the run (for the time-series line).
    cost_series: list[CostPoint] = []


class Event(BaseModel):
    ts: str
    kind: str
    agent_id: str | None = None
    issue_number: int | None = None
    detail: str | None = None


class AgentHealth(BaseModel):
    agent_id: str
    state: str
    current_issue: int | None = None
    tokens_since_last_pr: int = 0
    nudges: int = 0
    last_heartbeat: str | None = None
    heartbeat_age_seconds: int | None = None
    uptime_seconds: int | None = None       # since latest agent_spawned
    state_age_seconds: int | None = None     # since latest state-transition event


class CycleStatus(BaseModel):
    component: str
    last_run_at: str | None = None
    age_seconds: int | None = None
    stale: bool


class FleetHealth(BaseModel):
    agents: list[AgentHealth]
    counts: dict[str, int]                   # working/stuck/dead/idle/active
    cycles: list[CycleStatus]
    timers_firing: bool                       # supervisor cycle fresh == loop alive


class RateHealth(BaseModel):
    remaining: int | None = None
    limit: int | None = None
    min_remaining: int | None = None
    samples: int = 0
    healthy: bool


class RunHealth(BaseModel):
    # The pass/fail strip for judging an unattended run.
    fail_to_start: int                        # lost/failed work-order deliveries
    unresolved_stalls: int                    # stuck without clean resolution
    rate: RateHealth
    timers_firing: bool
    ok: bool                                  # overall pass/fail at a glance


class CostPoint(BaseModel):
    ts: str
    cumulative_tokens: int
    cumulative_usd: float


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
    # Multi-tenant context (additive): the acting org + the user's per-org role.
    org_id: str | None = None
    org_slug: str | None = None
    org_name: str | None = None
    role: str | None = None
