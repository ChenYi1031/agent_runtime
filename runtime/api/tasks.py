"""Phase 0 task API (PRD 9.1)."""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.api.schemas import TaskCreate
from runtime.db import get_db
from runtime.models import Task, TaskStep, TraceEvent, User
from runtime.orchestrator import events as events_mod
from runtime.orchestrator.state_machine import (InvalidStateTransition, can_transition,
                                                cas_transition)
from runtime.scenarios.loader import (PlanInvalidError, ScenarioNotFoundError,
                                      load_and_validate, topological_order)
from runtime.orchestrator import executor

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])

MUTABLE_STATES = {"PENDING", "RUNNING", "WAITING_APPROVAL", "PAUSED"}


def _get_task_or_404(session: Session, tenant_id: str, run_id: str) -> Task:
    task = session.get(Task, run_id)
    if task is None or task.tenant_id != tenant_id:
        raise HTTPException(status_code=404, detail="TASK_NOT_FOUND")
    return task


@router.post("", status_code=202)
def create_task(body: TaskCreate, identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    tenant_id = identity.tenant_id
    # analyst+ 才能创建任务（FR-20 RBAC；intern 只读）
    if identity.role not in ("admin", "analyst", "evaluator", "system"):
        raise HTTPException(status_code=403, detail="FORBIDDEN_ROLE")
    try:
        scenario = load_and_validate(db, body.scenario_id, body.scenario_version)
    except ScenarioNotFoundError:
        raise HTTPException(400, "SCENARIO_NOT_FOUND") from None
    except PlanInvalidError as exc:
        raise HTTPException(400, f"PLAN_INVALID: {exc.reason}") from None

    run_id = uuid.uuid4().hex[:16]
    task = Task(
        id=run_id, tenant_id=identity.tenant_id, user_id=body.user_id or identity.user_id,
        scenario_id=scenario["scenario_id"], scenario_version=scenario["version"],
        status="PENDING", version=0,
        input=body.input, model_version=body.model_version,
        harness_version=body.harness_version,
    )
    db.add(task)
    db.commit()
    events_mod.append_event(db, identity.tenant_id, run_id, "task_created",
                            payload={"scenario_id": task.scenario_id, "user_id": body.user_id or identity.user_id})
    executor.spawn(run_id)
    return {
        "run_id": run_id, "status": "PENDING", "scenario_id": task.scenario_id,
        "scenario_version": task.scenario_version,
    }


@router.get("")
def list_tasks(
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
):
    query = db.query(Task).filter(Task.tenant_id == identity.tenant_id)
    if status:
        query = query.filter(Task.status == status)
    total = query.count()
    rows = query.order_by(Task.created_at.desc()).offset(offset).limit(limit).all()
    return {
        "total": total,
        "tasks": [
            {
                "run_id": t.id, "status": t.status, "scenario_id": t.scenario_id,
                "scenario_version": t.scenario_version, "user_id": t.user_id,
                "model_version": t.model_version, "harness_version": t.harness_version,
                "current_step_id": t.current_step_id, "created_at": t.created_at,
            }
            for t in rows
        ],
    }


@router.get("/{run_id}")
def get_task(run_id: str, identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, identity.tenant_id, run_id)
    return {
        "run_id": task.id, "tenant_id": task.tenant_id, "user_id": task.user_id,
        "scenario_id": task.scenario_id, "scenario_version": task.scenario_version,
        "status": task.status, "version": task.version,
        "current_step_id": task.current_step_id,
        "input": task.input, "model_version": task.model_version,
        "harness_version": task.harness_version, "error_code": task.error_code,
        "created_at": task.created_at, "updated_at": task.updated_at,
    }


@router.get("/{run_id}/steps")
def list_steps(run_id: str, identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, identity.tenant_id, run_id)
    steps = (
        db.query(TaskStep)
        .filter(TaskStep.run_id == run_id)
        .order_by(TaskStep.id.asc())
        .all()
    )
    return {
        "run_id": run_id,
        "steps": [
            {
                "step_id": s.step_id, "name": s.name, "type": s.type, "tool": s.tool,
                "status": s.status, "args_digest": s.args_digest,
                "draft_digest": s.draft_digest, "output": s.output,
                "error_code": s.error_code, "retry_count": s.retry_count,
            }
            for s in steps
        ],
    }


@router.get("/{run_id}/events")
def list_events(
    run_id: str,
    after: int = 0,
    limit: int = 500,
    identity: Identity = Depends(get_identity),
    db: Session = Depends(get_db),
):
    task = _get_task_or_404(db, identity.tenant_id, run_id)
    query = db.query(TraceEvent).filter(
        TraceEvent.tenant_id == identity.tenant_id,
        TraceEvent.run_id == run_id,
        TraceEvent.seq > after,  # exclusive replay (FR-51)
    )
    total = query.count()
    rows = query.order_by(TraceEvent.seq.asc()).limit(limit).all()
    return {
        "run_id": run_id,
        "last_seq": rows[-1].seq if rows else after,
        "total_after": total,
        "events": [
            {
                "seq": e.seq, "event_id": e.event_id, "type": e.type,
                "step_id": e.step_id, "payload": e.payload, "created_at": e.created_at,
            }
            for e in rows
        ],
    }


def _transition_or_409(session: Session, task: Task, to_status: str) -> None:
    session.expire_all()
    fresh = session.get(Task, task.id)
    try:
        if not cas_transition(session, fresh, to_status):
            raise HTTPException(409, "INVALID_STATE_TRANSITION")
    except InvalidStateTransition as exc:
        raise HTTPException(409, f"INVALID_STATE_TRANSITION: {exc.from_status} -> {exc.to_status}") from None
    events_mod.append_event(session, task.tenant_id, task.id, "task_status_changed",
                            payload={"from": fresh.status, "to": to_status})


@router.post("/{run_id}/pause")
def pause_task(run_id: str, identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, identity.tenant_id, run_id)
    _transition_or_409(db, task, "PAUSED")
    # Phase 2: pause 释放租约，让 resume 立即能被新 Worker 接管
    from runtime.orchestrator.reliability_ops import release_lease_any

    release_lease_any(db, run_id)
    return {"run_id": run_id, "status": "PAUSED"}


@router.post("/{run_id}/resume")
def resume_task(run_id: str, identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, identity.tenant_id, run_id)
    if task.status == "WAITING_APPROVAL":
        raise HTTPException(409, "INVALID_STATE_TRANSITION: resume on WAITING_APPROVAL is forbidden")
    _transition_or_409(db, task, "RUNNING")
    executor.spawn(run_id)
    return {"run_id": run_id, "status": "RUNNING"}


@router.post("/{run_id}/cancel")
def cancel_task(run_id: str, identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    task = _get_task_or_404(db, identity.tenant_id, run_id)
    _transition_or_409(db, task, "CANCELLED")
    from runtime.orchestrator.reliability_ops import release_lease_any

    release_lease_any(db, run_id)
    return {"run_id": run_id, "status": "CANCELLED"}
