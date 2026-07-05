"""Read-only product API. Maps engine export data into product DTOs. No writes:
approve/reject/reprompt write-back is a separate, later, hardened stage.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import WorkspaceCtx, get_engine, get_workspace
from app.tenancy import TenantContext, get_tenant_context
from app.engine_client import EngineClient, EngineUnavailable
from app.metrics import compute_metrics
from app.monitoring import fleet_health, run_health
from app.schemas import (
    Agent,
    Attempt,
    Decision,
    Event,
    FleetHealth,
    Health,
    Metrics,
    QueueIssue,
    RunHealth,
    WorkspaceContext,
)

router = APIRouter(prefix="/api/v1", tags=["dashboard"])


def _engine_or_503(fn):
    try:
        return fn()
    except EngineUnavailable as exc:
        raise HTTPException(status_code=503, detail=f"engine unavailable: {exc}") from exc


@router.get("/health", response_model=Health)
def health(db: Session = Depends(get_db), engine: EngineClient = Depends(get_engine)) -> Health:
    product_db = True
    try:
        db.execute(text("SELECT 1"))
    except Exception:  # noqa: BLE001 — health must not raise
        product_db = False
    try:
        h = engine.health()
        return Health(status="ok" if product_db else "degraded", product_db=product_db,
                      engine_reachable=True, engine_contract_version=h.get("contract_version"))
    except EngineUnavailable as exc:
        return Health(status="degraded", product_db=product_db, engine_reachable=False,
                      detail=str(exc))


@router.get("/context", response_model=WorkspaceContext)
def context(ctx: TenantContext = Depends(get_tenant_context),
            ws: WorkspaceCtx = Depends(get_workspace)) -> WorkspaceContext:
    return WorkspaceContext(
        workspace_id=ws.id, workspace_name=ws.name, user_email=ctx.user_email,
        org_id=str(ctx.org_id), org_slug=ctx.org_slug, org_name=ctx.org_name,
        role=ctx.role.value,
    )


@router.get("/fleet", response_model=list[Agent])
def fleet(engine: EngineClient = Depends(get_engine)) -> list[Agent]:
    return [Agent.model_validate(a) for a in _engine_or_503(engine.fleet)]


@router.get("/queue", response_model=list[QueueIssue])
def queue(engine: EngineClient = Depends(get_engine)) -> list[QueueIssue]:
    return [QueueIssue.model_validate(i) for i in _engine_or_503(engine.queue)]


@router.get("/decisions", response_model=list[Decision])
def decisions(engine: EngineClient = Depends(get_engine)) -> list[Decision]:
    return [Decision.model_validate(d) for d in _engine_or_503(engine.decisions)]


@router.get("/attempts", response_model=list[Attempt])
def attempts(engine: EngineClient = Depends(get_engine)) -> list[Attempt]:
    return [Attempt.model_validate(a) for a in _engine_or_503(engine.attempts)]


@router.get("/metrics", response_model=Metrics)
def metrics(engine: EngineClient = Depends(get_engine)) -> Metrics:
    queue_rows = _engine_or_503(engine.queue)
    attempts_rows = _engine_or_503(engine.attempts)
    cost_doc = _engine_or_503(engine.cost)
    return compute_metrics(queue_rows, attempts_rows, cost_doc)


@router.get("/events", response_model=list[Event])
def events(engine: EngineClient = Depends(get_engine)) -> list[Event]:
    return [Event.model_validate(e) for e in _engine_or_503(engine.events)]


@router.get("/fleet/health", response_model=FleetHealth)
def fleet_health_endpoint(engine: EngineClient = Depends(get_engine)) -> FleetHealth:
    fleet_rows = _engine_or_503(engine.fleet)
    event_rows = _engine_or_503(engine.events)
    cycles = _engine_or_503(engine.health).get("cycles", {})
    return fleet_health(fleet_rows, event_rows, cycles)


@router.get("/run-health", response_model=RunHealth)
def run_health_endpoint(engine: EngineClient = Depends(get_engine)) -> RunHealth:
    event_rows = _engine_or_503(engine.events)
    samples = _engine_or_503(engine.rate)
    cycles = _engine_or_503(engine.health).get("cycles", {})
    fh = fleet_health([], event_rows, cycles)   # reuse cycle/timers logic
    return run_health(event_rows, samples, fh.timers_firing)
