"""Trace event append with per-run monotonic seq (FR-51, FR-46).

seq is allocated inside the transaction as max(seq)+1 per run; the unique
constraint UK(run_id, seq) catches concurrent allocation races.
"""
from __future__ import annotations

import uuid

from sqlalchemy import func
from sqlalchemy.orm import Session

from runtime.models import TraceEvent

EVENT_TYPES = {
    "task_created", "task_status_changed", "plan_generated", "plan_rejected",
    "step_started", "step_completed", "step_failed", "tool_call", "tool_result",
    "approval_required", "approval_decided", "checkpoint_saved", "report_finalized",
    "model_fallback", "trace",
}


def append_event(
    session: Session,
    tenant_id: str,
    run_id: str,
    event_type: str,
    step_id: str | None = None,
    payload: dict | None = None,
) -> TraceEvent:
    if event_type not in EVENT_TYPES:
        raise ValueError(f"unknown event type: {event_type}")
    next_seq = (
        session.query(func.coalesce(func.max(TraceEvent.seq), 0))
        .filter(TraceEvent.run_id == run_id)
        .scalar()
        + 1
    )
    event = TraceEvent(
        event_id=uuid.uuid4().hex,
        tenant_id=tenant_id,
        run_id=run_id,
        seq=next_seq,
        step_id=step_id,
        type=event_type,
        payload=payload or {},
    )
    session.add(event)
    session.commit()
    return event


def fetch_events_after(session: Session, tenant_id: str, run_id: str, after_seq: int = 0) -> list[TraceEvent]:
    """Exclusive replay: seq > after_seq AND run_id match AND tenant filter (PRD 8.3-4)."""
    return (
        session.query(TraceEvent)
        .filter(
            TraceEvent.tenant_id == tenant_id,
            TraceEvent.run_id == run_id,
            TraceEvent.seq > after_seq,
        )
        .order_by(TraceEvent.seq.asc())
        .all()
    )
