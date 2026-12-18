"""Task state machine with CAS transitions (FR-04, PRD 6.1 关键状态转移).

Transitions are enforced both by the in-memory guard (fast failure) and by a
SQL CAS update: UPDATE task SET status=:to, version=version+1 WHERE id=:id
AND status=:from AND version=:v  -> rowcount=0 => INVALID_STATE_TRANSITION.
"""
from __future__ import annotations

from sqlalchemy import update
from sqlalchemy.orm import Session

from runtime.models import Task

# Terminal states
TERMINAL_STATES = {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "CANCELLED"}

# Legal transitions (PRD 6.1)
TRANSITIONS: set[tuple[str, str]] = {
    # dispatch
    ("PENDING", "RUNNING"),
    # running
    ("RUNNING", "WAITING_APPROVAL"),
    ("RUNNING", "PAUSED"),
    ("RUNNING", "SUCCEEDED"),
    ("RUNNING", "PARTIAL_SUCCEEDED"),
    ("RUNNING", "FAILED"),
    ("RUNNING", "CANCELLED"),
    ("RUNNING", "PENDING"),  # lease recycle (Phase 2)
    # waiting approval
    ("WAITING_APPROVAL", "RUNNING"),   # APPROVAL_GRANTED (Phase 3)
    ("WAITING_APPROVAL", "FAILED"),    # REJECTED_FAIL / approval timeout
    ("WAITING_APPROVAL", "PAUSED"),
    ("WAITING_APPROVAL", "CANCELLED"),
    # paused
    ("PAUSED", "RUNNING"),
    ("PAUSED", "CANCELLED"),
    ("PAUSED", "FAILED"),  # pause timeout
}

# Step errors from which the task can still finish as PARTIAL_SUCCEEDED
DEGRADABLE_ERROR_CODES = {"FORBIDDEN_TOOL"}


class InvalidStateTransition(Exception):
    def __init__(self, from_status: str, to_status: str):
        super().__init__(f"INVALID_STATE_TRANSITION: {from_status} -> {to_status}")
        self.from_status = from_status
        self.to_status = to_status


def can_transition(from_status: str, to_status: str) -> bool:
    return (from_status, to_status) in TRANSITIONS


def cas_transition(session: Session, task: Task, to_status: str) -> bool:
    """Atomic CAS state transition. Returns True on success.

    On in-memory guard failure raises InvalidStateTransition; on DB CAS
    failure (rowcount=0, e.g. concurrent writer) returns False — callers
    should treat that as "lost the race" and re-read state.
    """
    if not can_transition(task.status, to_status):
        raise InvalidStateTransition(task.status, to_status)
    result = session.execute(
        update(Task)
        .where(Task.id == task.id, Task.status == task.status, Task.version == task.version)
        .values(status=to_status, version=Task.version + 1)
    )
    session.commit()
    if result.rowcount != 1:
        return False
    session.expire(task)
    return True
