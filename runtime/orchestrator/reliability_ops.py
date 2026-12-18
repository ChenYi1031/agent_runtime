"""Phase 2 reliability operations: lease, checkpoint CAS, idempotency 3-state.

fencing token semantics (PRD 8.3-2 / FR-07):
- lease.fencing_token increments on every acquire/takeover (lease generation);
- checkpoint writes require owner_token > stored fencing_token (CAS on token);
- late writes from a dead worker are rejected with LEASE_LOST.
"""
from __future__ import annotations

import uuid
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from runtime.chrono import as_utc as _as_utc
from runtime.models import utcnow
from runtime.orchestrator.reliability import Checkpoint, IdempotencyRecord, Lease

LEASE_TTL_S = 30


# ---------------------------------------------------------------- lease (FR-06)

def acquire_lease(session: Session, run_id: str, tenant_id: str, worker_id: str,
                  ttl_s: int = LEASE_TTL_S) -> dict | None:
    """获取租约：无租约/过期租约可获取（fencing token +1）；被持有返回 None。

    租约行不删除（pause/cancel 释放 = owner 置 released），fencing token 持久递增，
    保证旧 Worker 的代次永远小于新代次 (PRD 8.3-2)。
    """
    now = utcnow()
    lease = session.get(Lease, run_id)
    if lease is None:
        lease = Lease(run_id=run_id, tenant_id=tenant_id, owner_id=worker_id,
                      fencing_token=0, expires_at=now)
        session.add(lease)
    held = lease.owner_id not in (None, "", "released")
    if held and _as_utc(lease.expires_at) > now:
        if lease.owner_id == worker_id:
            lease.fencing_token += 1  # 自己重入：代次递增
            lease.expires_at = now + timedelta(seconds=ttl_s)
            session.commit()
            return {"fencing_token": lease.fencing_token, "expires_at": lease.expires_at}
        return None  # 他人持有且未过期
    # 新 acquire / 过期回收 / 释放后重取：token 递增（租约代次）
    lease.owner_id = worker_id
    lease.tenant_id = tenant_id
    lease.fencing_token += 1
    lease.expires_at = now + timedelta(seconds=ttl_s)
    session.commit()
    return {"fencing_token": lease.fencing_token, "expires_at": lease.expires_at}


def release_lease(session: Session, run_id: str, worker_id: str) -> bool:
    lease = session.get(Lease, run_id)
    if lease is None or lease.owner_id != worker_id:
        return False
    lease.owner_id = "released"
    lease.expires_at = utcnow()
    session.commit()
    return True


def release_lease_any(session: Session, run_id: str) -> None:
    """无条件释放租约（pause/cancel 等管理操作使用）；保留代次计数。"""
    lease = session.get(Lease, run_id)
    if lease is not None:
        lease.owner_id = "released"
        lease.expires_at = utcnow()
        session.commit()


def verify_lease(session: Session, run_id: str, worker_id: str, fencing_token: int) -> bool:
    lease = session.get(Lease, run_id)
    return (
        lease is not None
        and lease.owner_id == worker_id
        and lease.fencing_token == fencing_token
        and _as_utc(lease.expires_at) > utcnow()
    )


# ---------------------------------------------------------------- checkpoint (FR-07)

def write_checkpoint(session: Session, run_id: str, step_id: str, tenant_id: str,
                     owner_token: int, payload: dict) -> dict:
    """CAS 写 checkpoint：owner_token 必须 > 已存 fencing_token。

    Returns {"ok": True, "version", "fencing_token"} or {"ok": False, "reason": "FENCED"}.
    """
    row = session.get(Checkpoint, (run_id, step_id))
    if row is None:
        row = Checkpoint(run_id=run_id, step_id=step_id, tenant_id=tenant_id,
                         version=1, fencing_token=owner_token, payload=payload,
                         owner_token=str(owner_token))
        session.add(row)
        session.commit()
        return {"ok": True, "version": 1, "fencing_token": owner_token}
    if owner_token <= row.fencing_token:
        return {"ok": False, "reason": "FENCED",
                "stored_token": row.fencing_token, "attempted": owner_token}
    row.version += 1
    row.fencing_token = owner_token
    row.payload = payload
    row.owner_token = str(owner_token)
    row.updated_at = utcnow()
    session.commit()
    return {"ok": True, "version": row.version, "fencing_token": row.fencing_token}


def read_checkpoint(session: Session, run_id: str, step_id: str) -> Checkpoint | None:
    return session.get(Checkpoint, (run_id, step_id))


# ---------------------------------------------------------------- idempotency (FR-17/18)

def idem_get(session: Session, key: str) -> IdempotencyRecord | None:
    return session.get(IdempotencyRecord, key)


def idem_start(session: Session, *, key: str, tenant_id: str, run_id: str, step_id: str,
               tool_name: str, call_index: int, owner_token: int) -> str:
    """三态占位。返回 "STARTED" | "REPLAY"（SUCCEEDED 结果可直接回放）| "IN_PROGRESS"。

    IN_PROGRESS 占位可被更大 owner_token 接管（崩溃恢复）；同 token 视为重入。
    """
    row = session.get(IdempotencyRecord, key)
    if row is None:
        row = IdempotencyRecord(
            idempotency_key=key, tenant_id=tenant_id, run_id=run_id, step_id=step_id,
            tool_name=tool_name, call_index=call_index, status="IN_PROGRESS",
            owner_token=owner_token,
        )
        session.add(row)
        session.commit()
        return "STARTED"
    if row.status == "SUCCEEDED":
        return "REPLAY"
    if row.status == "FAILED":
        # FAILED 可重试：重置占位
        row.status = "IN_PROGRESS"
        row.owner_token = owner_token
        row.error_code = None
        session.commit()
        return "STARTED"
    # IN_PROGRESS：owner_token 更大 -> 接管；相同 -> 重入执行
    if owner_token >= row.owner_token:
        row.owner_token = owner_token
        session.commit()
        return "STARTED"
    return "IN_PROGRESS"


def idem_finish(session: Session, key: str, owner_token: int, *, result: dict | None = None,
                error_code: str | None = None) -> dict:
    """终态写回。owner_token 过小（已被更大代次接管）写入被拒。"""
    row = session.get(IdempotencyRecord, key)
    if row is None:
        return {"ok": False, "reason": "NOT_FOUND"}
    if owner_token < row.owner_token:
        return {"ok": False, "reason": "FENCED", "stored_token": row.owner_token}
    if error_code is not None:
        row.status = "FAILED"
        row.error_code = error_code
    else:
        row.status = "SUCCEEDED"
        row.result_json = result
    row.owner_token = owner_token
    row.updated_at = utcnow()
    session.commit()
    return {"ok": True, "status": row.status}


def idem_takeover_stale(session: Session, run_id: str, new_owner_token: int,
                        stale_after_s: int = 60) -> int:
    """崩溃恢复辅助：把该 run 的 IN_PROGRESS 占位按更大 token 接管，返回接管数。"""
    rows = (
        session.query(IdempotencyRecord)
        .filter(IdempotencyRecord.run_id == run_id,
                IdempotencyRecord.status == "IN_PROGRESS")
        .all()
    )
    count = 0
    for row in rows:
        if new_owner_token > row.owner_token:
            row.owner_token = new_owner_token
            count += 1
    session.commit()
    return count


def new_worker_id() -> str:
    return "worker-" + uuid.uuid4().hex[:8]
