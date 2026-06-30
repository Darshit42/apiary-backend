"""Read-only product API. Maps engine export data into product DTOs. No writes:
approve/reject/reprompt write-back is a separate, later, hardened stage.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db import get_db
from app.deps import CurrentUser, WorkspaceCtx, get_current_user, get_engine, get_workspace
from app.engine_client import EngineClient, EngineUnavailable
from app.metrics import compute_metrics
from app.schemas import (
    Agent,
    Attempt,
    Decision,
    Health,
    Metrics,
    QueueIssue,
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
def context(user: CurrentUser = Depends(get_current_user),
            ws: WorkspaceCtx = Depends(get_workspace)) -> WorkspaceContext:
    return WorkspaceContext(workspace_id=ws.id, workspace_name=ws.name, user_email=user.email)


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
