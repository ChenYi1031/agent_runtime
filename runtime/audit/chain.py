"""审计 hash chain (PRD 8.3-5): 按 tenant 分链，写时 FOR UPDATE 锁链尾。

hash_i = sha256(prev_hash + canonical_json(entry))；断链可被 verify_chain 检出 (US-07)。
"""
from __future__ import annotations

import hashlib
import json

from sqlalchemy.orm import Session

from runtime.models import AuditLog, utcnow

GENESIS = "0" * 64


def append_audit(session: Session, *, tenant_id: str, actor_id: str, action: str,
                 resource_type: str, resource_id: str, result: str,
                 trace_id: str | None = None, run_id: str | None = None,
                 step_id: str | None = None) -> AuditLog:
    """追加一条审计并挂链。FOR UPDATE 锁本 tenant 链尾，防并发竞态。"""
    prev = (
        session.query(AuditLog)
        .filter(AuditLog.tenant_id == tenant_id)
        .order_by(AuditLog.id.desc())
        .with_for_update()
        .first()
    )
    prev_hash = prev.hash if prev else GENESIS
    entry_ts = utcnow()
    row = AuditLog(
        tenant_id=tenant_id, actor_id=actor_id, action=action,
        resource_type=resource_type, resource_id=resource_id, result=result,
        trace_id=trace_id, run_id=run_id, step_id=step_id,
        prev_hash=prev_hash, created_at=entry_ts,
    )
    # 先 flush 拿到确定性字段，再计算 hash（entry ts 用最终落库值，verify 才能复算）
    session.add(row)
    session.flush()
    entry = {
        "tenant_id": tenant_id, "actor_id": actor_id, "action": action,
        "resource_type": resource_type, "resource_id": resource_id,
        "result": result, "ts": row.created_at.isoformat(),
    }
    row.hash = hashlib.sha256(
        (prev_hash + json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
        .encode("utf-8")
    ).hexdigest()
    session.commit()
    return row


def verify_chain(session: Session, tenant_id: str) -> dict:
    """校验 tenant 链完整性；返回 {"ok", "length", "broken_at"} (US-07)。"""
    rows = (
        session.query(AuditLog)
        .filter(AuditLog.tenant_id == tenant_id)
        .order_by(AuditLog.id.asc())
        .all()
    )
    prev_hash = GENESIS
    for idx, row in enumerate(rows):
        if row.prev_hash != prev_hash:
            return {"ok": False, "length": len(rows), "broken_at": idx}
        entry = {
            "tenant_id": row.tenant_id, "actor_id": row.actor_id, "action": row.action,
            "resource_type": row.resource_type, "resource_id": row.resource_id,
            "result": row.result, "ts": row.created_at.isoformat(),
        }
        expected = hashlib.sha256(
            (prev_hash + json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False))
            .encode("utf-8")
        ).hexdigest()
        if row.hash != expected:
            return {"ok": False, "length": len(rows), "broken_at": idx}
        prev_hash = row.hash
    return {"ok": True, "length": len(rows), "broken_at": None}
