"""审批 REST API (PRD 9.1 Phase 3): GET /approvals, approve, reject (FR-43)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.approval import service as approval_service
from runtime.approval.models import Approval
from runtime.db import get_db, SessionLocal
from runtime.orchestrator import executor, events as events_mod
from runtime.orchestrator.state_machine import cas_transition

router = APIRouter(prefix="/api/v1/approvals", tags=["approvals"])


@router.get("")
def list_approvals(status: str | None = None, identity: Identity = Depends(get_identity),
                   db: Session = Depends(get_db)):
    query = db.query(Approval).filter(Approval.tenant_id == identity.tenant_id)
    if status:
        query = query.filter(Approval.status == status)
    rows = query.order_by(Approval.created_at.desc()).limit(100).all()
    return {
        "approvals": [
            {
                "approval_id": a.id, "run_id": a.run_id, "step_id": a.step_id,
                "approval_type": a.approval_type, "tool_name": a.tool_name,
                "status": a.status, "requester_id": a.requester_id,
                "approver_id": a.approver_id,
                "required_approver_role": a.required_approver_role,
                "approval_policy": a.approval_policy,
                "args_digest": a.args_digest, "draft_digest": a.draft_digest,
                "created_at": a.created_at,
            }
            for a in rows
        ]
    }


class ApproveBody(BaseModel):
    user_id: str | None = None  # dev/test 便捷头场景；JWT 场景以身份为准


def _approver_dict(identity: Identity) -> dict:
    return {"user_id": identity.user_id, "tenant_id": identity.tenant_id, "role": identity.role}


@router.post("/{approval_id}/approve")
def approve(approval_id: str, body: ApproveBody | None = None,
            identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    result = approval_service.approve(db, approval_id, _approver_dict(identity))
    if not result["ok"]:
        code = result["reason"]
        status = 404 if code == "APPROVAL_NOT_FOUND" else 409
        raise HTTPException(status, code)
    # 事件：审批已决定（待 resume 消费令牌）
    approval = db.get(Approval, approval_id)
    events_mod.append_event(db, identity.tenant_id, approval.run_id, "approval_decided",
                            step_id=approval.step_id,
                            payload={"decision": "approved", "approval_id": approval_id,
                                     "approver_id": identity.user_id, "token_id": result["token_id"]})
    return result


@router.post("/{approval_id}/reject")
def reject(approval_id: str, body: ApproveBody | None = None,
           identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    result = approval_service.reject(db, approval_id, _approver_dict(identity))
    if not result["ok"]:
        code = result["reason"]
        status = 404 if code == "APPROVAL_NOT_FOUND" else 409
        raise HTTPException(status, code)
    approval = db.get(Approval, approval_id)
    events_mod.append_event(db, identity.tenant_id, approval.run_id, "approval_decided",
                            step_id=approval.step_id,
                            payload={"decision": "rejected", "approval_id": approval_id,
                                     "approver_id": identity.user_id})
    # FR-25: FAIL_ON_REJECT -> 任务 FAILED
    if result.get("policy") == "FAIL_ON_REJECT":
        task = db.get(TaskModel, approval.run_id)
        if task is not None and task.status == "WAITING_APPROVAL":
            if cas_transition(db, task, "FAILED"):
                task.error_code = "APPROVAL_REJECTED"
                db.commit()
                events_mod.append_event(db, identity.tenant_id, approval.run_id,
                                        "task_status_changed",
                                        payload={"from": "WAITING_APPROVAL", "to": "FAILED",
                                                 "reason": "approval rejected"})
    return result


# resume：审批通过后消费令牌并推进任务（供任务详情页/演示调用）
@router.post("/{approval_id}/resume")
def resume_with_token(approval_id: str, body: dict | None = None,
                      identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    body = body or {}
    token_id = body.get("token_id")
    if not token_id:
        raise HTTPException(400, "TOKEN_REQUIRED")
    approval = db.get(Approval, approval_id)
    if approval is None or approval.tenant_id != identity.tenant_id:
        raise HTTPException(404, "APPROVAL_NOT_FOUND")
    if approval.status != "approved":
        raise HTTPException(409, "APPROVAL_NOT_APPROVED")

    # FR-56: 原子消费（四眼/角色/摘要全在 WHERE 里）
    try:
        approval_service.consume_token_atomic(
            db, token_id=token_id, tenant_id=identity.tenant_id,
            run_id=approval.run_id, step_id=approval.step_id,
            approval_id=approval_id, args_digest=approval.args_digest,
            draft_digest=approval.draft_digest, actor_role=identity.role,
        )
    except approval_service.ApprovalTokenInvalid:
        raise HTTPException(409, "APPROVAL_TOKEN_INVALID") from None

    # WAITING_APPROVAL -> RUNNING（状态机守卫）
    task = db.get(TaskModel, approval.run_id)
    if task is None or task.status != "WAITING_APPROVAL":
        raise HTTPException(409, "INVALID_STATE_TRANSITION")
    if not cas_transition(db, task, "RUNNING"):
        raise HTTPException(409, "INVALID_STATE_TRANSITION")
    events_mod.append_event(db, identity.tenant_id, task.id, "task_status_changed",
                            payload={"from": "WAITING_APPROVAL", "to": "RUNNING",
                                     "via": "approval_resume"})
    # 释放 WAITING_APPROVAL 期间旧 Worker 持有的租约，让新 Worker 立即接管
    from runtime.orchestrator.reliability_ops import release_lease_any

    release_lease_any(db, task.id)
    # s6b step 标记完成（冻结参数已通过审批）
    from runtime.models import TaskStep as TS

    row = db.query(TS).filter(TS.run_id == task.id, TS.step_id == approval.step_id).first()
    if row is not None:
        row.output = {**(row.output or {}), "approval_consumed": True, "token_id": token_id}
        db.commit()
    executor.spawn(task.id)
    return {"run_id": task.id, "status": "RUNNING", "token_consumed": True}


# 避免循环 import：Task 模型延迟引用
from runtime.models import Task as TaskModel  # noqa: E402
