"""审批服务 (Phase 3): 审批单 + 一次性短时令牌 + 参数冻结。

核心不变量 (PRD 10.4 / FR-56):
- 令牌原子消费用 SQL 条件 UPDATE，rowcount=1 才放行；
- 消费条件包含 tenant/run/step/approval_id/args_digest/draft_digest/四眼/角色/未过期；
- 审批后参数冻结（FR-55）：LLM 不得重新生成参数，任务只读 frozen_args。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import timedelta

from sqlalchemy import update
from sqlalchemy.orm import Session

from runtime.models import utcnow
from runtime.approval.models import Approval, ApprovalToken

TOKEN_TTL_S = 600  # FR-24: TTL 5–15 分钟
_TOKEN_SECRET = b"agent-runtime-approval-token-demo-secret"


class ApprovalTokenInvalid(Exception):
    """FR-24: 令牌无效/过期/已消费/摘要不一致/四眼或角色不符。"""


def _sign(payload: dict) -> str:
    canon = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hmac.new(_TOKEN_SECRET, canon.encode("utf-8"), hashlib.sha256).hexdigest()


def create_token(session: Session, approval: Approval) -> ApprovalToken:
    """审批通过后签发一次性短时令牌（FR-24/FR-52 完整字段）。"""
    token_id = uuid.uuid4().hex[:24]
    payload = {
        "token_id": token_id,
        "tenant_id": approval.tenant_id,
        "approval_id": approval.id,
        "run_id": approval.run_id,
        "step_id": approval.step_id,
        "requester_id": approval.requester_id,
        "approver_id": approval.approver_id,
        "required_approver_role": approval.required_approver_role,
        "args_digest": approval.args_digest,
        "draft_digest": approval.draft_digest,
    }
    row = ApprovalToken(
        token_id=token_id,
        tenant_id=approval.tenant_id,
        approval_id=approval.id,
        run_id=approval.run_id,
        step_id=approval.step_id,
        requester_id=approval.requester_id,
        approver_id=approval.approver_id,
        required_approver_role=approval.required_approver_role,
        args_digest=approval.args_digest,
        draft_digest=approval.draft_digest,
        signature=_sign(payload),
        status="issued",
        issued_at=utcnow(),
        expires_at=utcnow() + timedelta(seconds=TOKEN_TTL_S),
    )
    session.add(row)
    session.commit()
    return row


def consume_token_atomic(
    session: Session,
    *,
    token_id: str,
    tenant_id: str,
    run_id: str,
    step_id: str,
    approval_id: str,
    args_digest: str | None,
    draft_digest: str | None,
    actor_role: str,
) -> dict:
    """FR-56: SQL 原子消费，rowcount=1 才放行；否则 APPROVAL_TOKEN_INVALID。

    四眼（approver != requester）与角色匹配都在 WHERE 条件里，与消费是同一原子操作。
    """
    result = session.execute(
        update(ApprovalToken)
        .where(
            ApprovalToken.token_id == token_id,
            ApprovalToken.tenant_id == tenant_id,
            ApprovalToken.approval_id == approval_id,
            ApprovalToken.run_id == run_id,
            ApprovalToken.step_id == step_id,
            ApprovalToken.status == "issued",
            ApprovalToken.expires_at > utcnow(),
            ApprovalToken.args_digest == args_digest,
            ApprovalToken.draft_digest == draft_digest,
            ApprovalToken.approver_id != ApprovalToken.requester_id,  # 四眼
            ApprovalToken.required_approver_role == actor_role,        # FR-54 角色
        )
        .values(status="consumed", consumed_at=utcnow())
    )
    session.commit()
    if result.rowcount != 1:
        raise ApprovalTokenInvalid("APPROVAL_TOKEN_INVALID")
    return session.get(ApprovalToken, token_id).to_dict()


def approve(session: Session, approval_id: str, approver: dict) -> dict:
    """批准审批单（FR-54 四眼/角色）。approver: {user_id, tenant_id, role}。"""
    approval = session.get(Approval, approval_id)
    if approval is None or approval.tenant_id != approver["tenant_id"]:
        return {"ok": False, "reason": "APPROVAL_NOT_FOUND"}
    if approval.status != "pending":
        return {"ok": False, "reason": f"APPROVAL_NOT_PENDING({approval.status})"}
    if approver["user_id"] == approval.requester_id:
        return {"ok": False, "reason": "SELF_APPROVAL_FORBIDDEN"}
    if approver["role"] != approval.required_approver_role:
        return {"ok": False, "reason": "ROLE_MISMATCH"}

    approval.approver_id = approver["user_id"]
    approval.status = "approved"
    session.commit()
    token = create_token(session, approval)
    return {"ok": True, "approval_id": approval.id, "token_id": token.token_id,
            "expires_at": token.expires_at}


def reject(session: Session, approval_id: str, approver: dict, reason: str = "") -> dict:
    """拒绝审批单（FR-25：FAIL_ON_REJECT -> 任务 FAILED，由调用方处理状态机）。"""
    approval = session.get(Approval, approval_id)
    if approval is None or approval.tenant_id != approver["tenant_id"]:
        return {"ok": False, "reason": "APPROVAL_NOT_FOUND"}
    if approval.status != "pending":
        return {"ok": False, "reason": f"APPROVAL_NOT_PENDING({approval.status})"}
    if approver["user_id"] == approval.requester_id:
        return {"ok": False, "reason": "SELF_APPROVAL_FORBIDDEN"}
    if approver["role"] != approval.required_approver_role:
        return {"ok": False, "reason": "ROLE_MISMATCH"}
    approval.approver_id = approver["user_id"]
    approval.status = "rejected"
    session.commit()
    return {"ok": True, "approval_id": approval.id, "policy": approval.approval_policy}
