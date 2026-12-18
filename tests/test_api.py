"""Phase 0 API 端到端: 202/PENDING、跨租户 404、events 补发、完整跑通、s6a、
完整模板停审批、pause/resume/cancel、intern mock deny."""
import pytest
from fastapi.testclient import TestClient

from runtime.db import SessionLocal
from runtime.approval.models import Approval
from runtime.models import Report

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}
T2 = {"X-Tenant-Id": "t2", "X-User-Id": "t2_analyst_1"}


def _client() -> TestClient:
    from runtime.api.app import app

    return TestClient(app)


def _create(client, scenario_id, user_id="t1_analyst_1", tenant_headers=None, customer="c_zhang"):
    resp = client.post("/api/v1/tasks", headers=tenant_headers or T1, json={
        "user_id": user_id,
        "scenario_id": scenario_id,
        "input": {"customer_id": customer},
    })
    assert resp.status_code == 202, resp.text
    return resp.json()["run_id"]


def _wait(client, run_id, statuses, timeout=15.0):
    import time

    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.05)
    raise TimeoutError(f"task {run_id} stuck at {body}")


def test_create_task_202(client):
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert body["run_id"] == run_id
    assert body["tenant_id"] == "t1"


def test_cross_tenant_404(client):
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    assert client.get(f"/api/v1/tasks/{run_id}", headers=T2).status_code == 404
    assert client.get(f"/api/v1/tasks/{run_id}/events", headers=T2).status_code == 404
    assert client.post(f"/api/v1/tasks/{run_id}/pause", headers=T2).status_code == 404


def test_events_replay_exclusive(client):
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    _wait(client, run_id, {"SUCCEEDED"})
    full = client.get(f"/api/v1/tasks/{run_id}/events", headers=T1).json()
    seqs = [e["seq"] for e in full["events"]]
    assert seqs == sorted(seqs) and len(seqs) == len(set(seqs)) and seqs[0] == 1
    mid = seqs[len(seqs) // 2]
    tail = client.get(f"/api/v1/tasks/{run_id}/events?after={mid}", headers=T1).json()
    tail_seqs = [e["seq"] for e in tail["events"]]
    assert tail_seqs and tail_seqs[0] == mid + 1
    assert set(tail_seqs) == {s for s in seqs if s > mid}


def test_full_run_succeeded_final_report(client):
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    task = _wait(client, run_id, {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED"})
    assert task["status"] == "SUCCEEDED"
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    assert len(steps) == 8
    assert all(s["status"] == "SUCCEEDED" for s in steps)
    s6a = next(s for s in steps if s["step_id"] == "s6a")
    assert s6a["output"]["executed"] is False
    assert "approval_id" not in s6a["output"]
    assert s6a["output"]["draft_digest"]
    with SessionLocal() as session:
        report = session.query(Report).filter(Report.run_id == run_id).first()
        assert report.status == "final"
        assert report.executed is False
        assert report.draft_approval_id is None
        assert report.execution_approval_id is None
        assert report.approved_by is None


def test_s6a_draft_digest_recomputable(client):
    from runtime.tools.normalize import args_digest

    run_id = _create(client, "zhang_review_no_business_approval_v1")
    _wait(client, run_id, {"SUCCEEDED"})
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    s6a = next(s for s in steps if s["step_id"] == "s6a")
    recomputed = args_digest(s6a["output"]["suggestions"])
    assert recomputed == s6a["output"]["draft_digest"]


def test_full_template_stops_at_s6b(client):
    """完整模板停 WAITING_APPROVAL 1 条 (PRD 14 清单 7)."""
    run_id = _create(client, "zhang_review_v1")
    task = _wait(client, run_id, {"WAITING_APPROVAL", "SUCCEEDED", "FAILED"})
    assert task["status"] == "WAITING_APPROVAL"  # 绝不 SUCCEEDED
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    assert len(steps) == 7  # s1..s5 + s6a + s6b 已记录
    s6b = next(s for s in steps if s["step_id"] == "s6b")
    assert s6b["status"] == "SUCCEEDED"  # gate 本身成功执行（冻结 + 开单）
    assert s6b["output"]["approval_required"] is True
    with SessionLocal() as session:
        approvals = session.query(Approval).filter(Approval.run_id == run_id).all()
        assert len(approvals) == 1
        assert approvals[0].status == "pending"
        assert approvals[0].required_approver_role == "risk_approver"
    # resume on WAITING_APPROVAL -> 409 (FR-03)
    assert client.post(f"/api/v1/tasks/{run_id}/resume", headers=T1).status_code == 409


def test_pause_resume_cancel(client):
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    # 等它跑完再验证状态操作语义（8 步太快，先跑完）
    _wait(client, run_id, {"SUCCEEDED"})
    # 终态操作 -> 409
    assert client.post(f"/api/v1/tasks/{run_id}/pause", headers=T1).status_code == 409
    assert client.post(f"/api/v1/tasks/{run_id}/resume", headers=T1).status_code == 409
    assert client.post(f"/api/v1/tasks/{run_id}/cancel", headers=T1).status_code == 409


def test_cancel_pending_then_409(client):
    run_id = _create(client, "zhang_review_no_business_approval_v1", customer="c_05")
    # c_05 空持仓 -> s3 未解析变量 -> FAILED（fail-closed 验证）
    task = _wait(client, run_id, {"FAILED"})
    assert task["error_code"] == "TOOL_SCHEMA_INVALID"
    assert client.post(f"/api/v1/tasks/{run_id}/cancel", headers=T1).status_code == 409


def test_intern_write_denied_partial(client):
    """intern 调写工具 FORBIDDEN_TOOL fail-closed，任务 PARTIAL_SUCCEEDED（FR-08/FR-21）。"""
    run_id = _create(client, "deny_probe_v1", user_id="t1_intern_1")
    task = _wait(client, run_id, {"PARTIAL_SUCCEEDED", "FAILED", "SUCCEEDED"})
    assert task["status"] == "PARTIAL_SUCCEEDED"
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    s2 = next(s for s in steps if s["step_id"] == "s2")
    assert s2["status"] == "FAILED"
    assert s2["error_code"] == "FORBIDDEN_TOOL"
    s3 = next(s for s in steps if s["step_id"] == "s3")
    assert s3["status"] == "SUCCEEDED"  # 其余步骤继续


def test_analyst_write_requires_approval_fails_task(client):
    """analyst 对 trade-executor.execute 是 require_approval；Phase 0 无审批流，
    走 APPROVAL_REQUIRED -> 任务 FAILED（Phase 3 转为审批 gate）。"""
    run_id = _create(client, "deny_probe_v1", user_id="t1_analyst_1")
    task = _wait(client, run_id, {"FAILED", "PARTIAL_SUCCEEDED", "SUCCEEDED"})
    assert task["status"] == "FAILED"
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    s2 = next(s for s in steps if s["step_id"] == "s2")
    assert s2["error_code"] == "APPROVAL_REQUIRED"


def test_list_tasks_tenant_scoped(client):
    r1 = _create(client, "zhang_review_no_business_approval_v1")
    r2 = _create(client, "zhang_review_no_business_approval_v1", tenant_headers=T2,
                 user_id="t2_analyst_1", customer="c_07")
    t1_list = client.get("/api/v1/tasks", headers=T1).json()
    t2_list = client.get("/api/v1/tasks", headers=T2).json()
    t1_ids = {t["run_id"] for t in t1_list["tasks"]}
    t2_ids = {t["run_id"] for t in t2_list["tasks"]}
    assert r1 in t1_ids and r1 not in t2_ids
    assert r2 in t2_ids and r2 not in t1_ids


def _wait_running(client, run_id, timeout=15.0):
    import time

    deadline = time.time() + timeout
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body["status"] == "RUNNING":
            return body
        time.sleep(0.02)
    raise TimeoutError(f"task never entered RUNNING: {body}")


def test_pause_resume_midrun(client, monkeypatch):
    """RUNNING 中途 pause -> PAUSED -> resume -> 跑完 (FR-03 / 13.5)。"""
    import time

    from runtime import config as runtime_config

    monkeypatch.setattr(runtime_config, "STEP_DELAY_S", 0.3)
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    _wait_running(client, run_id)
    assert client.post(f"/api/v1/tasks/{run_id}/pause", headers=T1).status_code == 200
    body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert body["status"] == "PAUSED"
    paused_version = body["version"]
    time.sleep(0.5)  # 确认确实停住了
    body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert body["status"] == "PAUSED" and body["version"] == paused_version
    # resume 后跑完全部 8 步
    assert client.post(f"/api/v1/tasks/{run_id}/resume", headers=T1).status_code == 200
    task = _wait(client, run_id, {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED"})
    assert task["status"] == "SUCCEEDED"
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    assert all(s["status"] == "SUCCEEDED" for s in steps)


def test_cancel_midrun(client, monkeypatch):
    """RUNNING 中途 cancel -> CANCELLED，剩余步骤不再执行 (FR-03)。"""
    from runtime import config as runtime_config

    monkeypatch.setattr(runtime_config, "STEP_DELAY_S", 0.3)
    run_id = _create(client, "zhang_review_no_business_approval_v1")
    _wait_running(client, run_id)
    assert client.post(f"/api/v1/tasks/{run_id}/cancel", headers=T1).status_code == 200
    task = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert task["status"] == "CANCELLED"
    import time

    time.sleep(0.6)
    body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert body["status"] == "CANCELLED"  # 不会复活
    assert client.post(f"/api/v1/tasks/{run_id}/cancel", headers=T1).status_code == 409
    assert client.post(f"/api/v1/tasks/{run_id}/pause", headers=T1).status_code == 409
