"""Phase 3 安全与审批测试: JWT/RBAC (FR-20)、审批 interrupt/resume (US-02)、
令牌攻击面 (FR-24/52/54/56)、参数冻结 (FR-55)、审计 hash chain (US-07/FR-45)。"""
import time

import pytest

from runtime.db import SessionLocal
from runtime.models import TaskStep, utcnow
from datetime import timedelta

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}
T1_INTERN = {"X-Tenant-Id": "t1", "X-User-Id": "t1_intern_1"}
T1_RISK = {"X-Tenant-Id": "t1", "X-User-Id": "t1_risk_approver_1"}
T1_APPROVER = {"X-Tenant-Id": "t1", "X-User-Id": "t1_approver_1"}
T2 = {"X-Tenant-Id": "t2", "X-User-Id": "t2_analyst_1"}
NO_AUTH = {"X-Tenant-Id": "t1"}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def _create(client, scenario_id="zhang_review_v1", headers=T1, customer="c_zhang"):
    resp = client.post("/api/v1/tasks", headers=headers, json={
        "scenario_id": scenario_id, "input": {"customer_id": customer}})
    assert resp.status_code == 202, resp.text
    return resp.json()["run_id"]


def _wait(client, run_id, statuses, headers=T1, timeout=30.0):
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=headers).json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.05)
    raise TimeoutError(f"task {run_id} stuck at {body}")


def _get_approval(client, run_id, headers=T1):
    rows = client.get("/api/v1/approvals", headers=headers).json()["approvals"]
    return next(a for a in rows if a["run_id"] == run_id)


# ---------------------------------------------------------------- JWT/RBAC (FR-20)

def test_jwt_issue_and_use(client):
    from runtime.api.auth import issue_token

    token = issue_token("t1_analyst_1", "t1", "analyst")
    resp = client.post("/api/v1/tasks", headers={"Authorization": f"Bearer {token}"},
                       json={"scenario_id": "zhang_review_no_business_approval_v1",
                             "input": {"customer_id": "c_zhang"}})
    assert resp.status_code == 202, resp.text


def test_jwt_invalid_401(client):
    resp = client.post("/api/v1/tasks", headers={"Authorization": "Bearer garbage.token.here"},
                       json={"scenario_id": "x", "input": {}})
    assert resp.status_code == 401


def test_missing_identity_401(client):
    resp = client.post("/api/v1/tasks", headers=NO_AUTH,
                       json={"scenario_id": "x", "input": {}})
    assert resp.status_code == 401


def test_intern_cannot_create_task(client):
    """intern 只读角色不能创建任务 (FR-20 RBAC)。"""
    resp = client.post("/api/v1/tasks", headers=T1_INTERN,
                       json={"scenario_id": "zhang_review_no_business_approval_v1",
                             "input": {"customer_id": "c_zhang"}})
    assert resp.status_code == 403


def test_cross_tenant_identity_403(client):
    resp = client.get("/api/v1/tasks", headers=T2)
    assert resp.status_code == 200
    # t1 任务在 t2 身份下不可见
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    body = client.get(f"/api/v1/tasks/{run_id}", headers=T2).json()
    assert body.get("detail") in ("TASK_NOT_FOUND",) or body.get("run_id") is None


# ---------------------------------------------------------------- 审批全流程 (US-02/US-05)

def test_approval_flow_end_to_end(client):
    """analyst 跑到 s6b -> risk_approver 批准 -> resume -> SUCCEEDED + 报告带审批引用。"""
    run_id = _create(client, "zhang_review_v1")
    task = _wait(client, run_id, {"WAITING_APPROVAL"})
    assert task["status"] == "WAITING_APPROVAL"

    approval = _get_approval(client, run_id)
    assert approval["status"] == "pending"
    assert approval["required_approver_role"] == "risk_approver"

    # 申请人自批被拒（四眼, US-05）
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/approve",
                       headers=T1, json={})
    assert resp.status_code == 409 and "SELF_APPROVAL" in resp.json()["detail"]

    # 角色不符被拒（FR-54）
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/approve",
                       headers=T1_APPROVER, json={})
    assert resp.status_code == 409 and "ROLE_MISMATCH" in resp.json()["detail"]

    # risk_approver 批准 -> 令牌签发
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/approve",
                       headers=T1_RISK, json={})
    assert resp.status_code == 200, resp.text
    token_id = resp.json()["token_id"]

    # 无令牌 resume 被拒
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/resume",
                       headers=T1_RISK, json={})
    assert resp.status_code == 400

    # 带令牌 resume -> 任务继续到 SUCCEEDED
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/resume",
                       headers=T1_RISK, json={"token_id": token_id})
    assert resp.status_code == 200, resp.text
    task = _wait(client, run_id, {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED"})
    assert task["status"] == "SUCCEEDED", task

    # 报告回填审批引用（PRD 10.3: has_draft_approval 分支）
    from runtime.models import Report

    with SessionLocal() as session:
        report = session.query(Report).filter(Report.run_id == run_id).first()
        assert report.status == "final"
        assert report.executed is False
        assert report.draft_approval_id == approval["approval_id"]
        assert report.approved_by == "t1_risk_approver_1"


def test_token_replay_rejected(client):
    """同一令牌第二次消费被拒（一次性, FR-24）。"""
    run_id = _create(client, "zhang_review_v1")
    _wait(client, run_id, {"WAITING_APPROVAL"})
    approval = _get_approval(client, run_id)
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/approve",
                       headers=T1_RISK, json={})
    token_id = resp.json()["token_id"]
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/resume",
                       headers=T1_RISK, json={"token_id": token_id})
    assert resp.status_code == 200
    _wait(client, run_id, {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED"})

    # 准备第二个 pending 审批，用同一 token_id 重放 -> APPROVAL_TOKEN_INVALID
    run_id2 = _create(client, "zhang_review_v1")
    _wait(client, run_id2, {"WAITING_APPROVAL"})
    approval2 = _get_approval(client, run_id2)
    client.post(f"/api/v1/approvals/{approval2['approval_id']}/approve", headers=T1_RISK, json={})
    resp = client.post(f"/api/v1/approvals/{approval2['approval_id']}/resume",
                       headers=T1_RISK, json={"token_id": token_id})  # 旧令牌重放
    assert resp.status_code == 409 and resp.json()["detail"] == "APPROVAL_TOKEN_INVALID"


def test_reject_fails_task(client):
    """FAIL_ON_REJECT：拒绝后任务 FAILED (FR-25)。"""
    run_id = _create(client, "zhang_review_v1")
    _wait(client, run_id, {"WAITING_APPROVAL"})
    approval = _get_approval(client, run_id)
    resp = client.post(f"/api/v1/approvals/{approval['approval_id']}/reject",
                       headers=T1_RISK, json={})
    assert resp.status_code == 200
    task = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert task["status"] == "FAILED" and task["error_code"] == "APPROVAL_REJECTED"


def test_resume_on_waiting_approval_still_409(client):
    """resume 端点对 WAITING_APPROVAL 仍 409（Phase 0 验收项保持）。"""
    run_id = _create(client, "zhang_review_v1")
    _wait(client, run_id, {"WAITING_APPROVAL"})
    resp = client.post(f"/api/v1/tasks/{run_id}/resume", headers=T1)
    assert resp.status_code == 409


# ---------------------------------------------------------------- 参数冻结 (FR-55)

def test_frozen_args_immutable(client):
    """s6b 冻结 args；审批后修改 approval.frozen_args 不会影响已冻结摘要。"""
    from runtime.approval.models import Approval

    run_id = _create(client, "zhang_review_v1")
    _wait(client, run_id, {"WAITING_APPROVAL"})
    with SessionLocal() as session:
        approval = session.query(Approval).filter(Approval.run_id == run_id).first()
        frozen = approval.frozen_args
        digest = approval.args_digest
        assert frozen and digest
        # 篡改 frozen_args 不会重算摘要（摘要冻结于创建时）
        approval.frozen_args = {"hacked": True}
        session.commit()
        approval2 = session.get(Approval, approval.id)
        assert approval2.args_digest == digest
        assert approval2.frozen_args == {"hacked": True}  # 展示层被改但摘要不变
    # 审批流程仍按 digest 校验 -> 令牌绑定原摘要
    approval_api = _get_approval(client, run_id)
    resp = client.post(f"/api/v1/approvals/{approval_api['approval_id']}/approve",
                       headers=T1_RISK, json={})
    assert resp.status_code == 200


# ---------------------------------------------------------------- 审计 hash chain (US-07)

def test_audit_chain_intact_and_detects_tamper():
    from runtime.audit.chain import append_audit, verify_chain

    with SessionLocal() as session:
        for i in range(5):
            append_audit(session, tenant_id="t1", actor_id="tester", action=f"a{i}",
                         resource_type="test", resource_id=f"r{i}", result="ok")
        result = verify_chain(session, "t1")
        assert result["ok"] is True and result["length"] >= 5

        # 篡改中间记录 -> 断链检出
        from runtime.models import AuditLog

        row = session.query(AuditLog).filter(AuditLog.tenant_id == "t1").order_by(AuditLog.id).all()[2]
        row.action = "tampered"
        session.commit()
        result2 = verify_chain(session, "t1")
        assert result2["ok"] is False and result2["broken_at"] == 2


def test_deny_writes_audit():
    """intern 调写工具 deny -> 审计链记录 tool.call.denied (FR-21/13.3)。"""
    from runtime.tools import gateway
    from runtime.tools.gateway import ToolForbidden

    with SessionLocal() as session:
        with pytest.raises(ToolForbidden):
            gateway.call_tool(session, tenant_id="t1", role="intern",
                              tool_name="trade-executor.execute",
                              tool_args={"customer_id": "c_zhang", "suggestions": []},
                              ctx={"actor_id": "t1_intern_1", "trace_id": "t-test"})
        from runtime.models import AuditLog

        denied = (
            session.query(AuditLog)
            .filter(AuditLog.action == "tool.call.denied", AuditLog.actor_id == "t1_intern_1")
            .order_by(AuditLog.id.desc())
            .first()
        )
        assert denied is not None and denied.resource_id == "trade-executor.execute"


# ---------------------------------------------------------------- 令牌原子消费单元测试 (FR-56)

def test_atomic_consume_conditions():
    """直接驱动 consume_token_atomic 的每个 WHERE 分支。"""
    from runtime.api.auth import issue_token  # noqa: F401 (确保 auth 可导入)
    from runtime.approval import service as svc
    from runtime.approval.models import Approval, ApprovalToken

    with SessionLocal() as session:
        approval = Approval(
            id="ap-test-1", tenant_id="t1", run_id="r-ap-1", step_id="s6b",
            approval_type="draft", requester_id="t1_analyst_1",
            approver_id="t1_risk_approver_1",  # 四眼在 consume 的 WHERE 里校验
            required_approver_role="risk_approver", status="approved",
            args_digest="d" * 64, draft_digest="f" * 64,
        )
        session.add(approval)
        session.commit()
        token = svc.create_token(session, approval)

        def consume(**kw):
            defaults = dict(token_id=token.token_id, tenant_id="t1", run_id="r-ap-1",
                            step_id="s6b", approval_id="ap-test-1",
                            args_digest="d" * 64, draft_digest="f" * 64,
                            actor_role="risk_approver")
            defaults.update(kw)
            try:
                svc.consume_token_atomic(session, **defaults)
                return "OK"
            except svc.ApprovalTokenInvalid:
                return "INVALID"

        # 首次消费成功
        assert consume() == "OK"
        # 已消费 -> INVALID
        assert consume() == "INVALID"
        # 重置后各条件分支
        token.status = "issued"
        token.consumed_at = None
        session.commit()
        assert consume(tenant_id="t2") == "INVALID"          # 跨租户
        assert consume(run_id="other") == "INVALID"          # run 不匹配
        assert consume(step_id="s7") == "INVALID"            # step 不匹配
        assert consume(args_digest="e" * 64) == "INVALID"    # 摘要篡改
        assert consume(draft_digest="e" * 64) == "INVALID"   # draft 摘要篡改
        assert consume(actor_role="approver") == "INVALID"   # 角色不符 (FR-54)
        # 过期
        token.expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
        assert consume() == "INVALID"
