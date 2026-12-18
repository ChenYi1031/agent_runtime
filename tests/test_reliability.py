"""Phase 2 可靠性测试: 崩溃恢复 / 幂等三态回放 / fencing token (PRD 13.2)."""
import threading
import time

import pytest

from runtime.db import SessionLocal
from runtime.models import TaskStep
from runtime.orchestrator import executor as executor_mod
from runtime.orchestrator.reliability_ops import (
    acquire_lease, idem_finish, idem_start, release_lease_any, verify_lease,
    write_checkpoint, new_worker_id,
)
from runtime.tools.normalize import idempotency_key

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def _create(client, scenario_id="zhang_review_no_business_approval_v1", customer="c_zhang"):
    resp = client.post("/api/v1/tasks", headers=T1, json={
        "user_id": "t1_analyst_1", "scenario_id": scenario_id, "input": {"customer_id": customer}})
    assert resp.status_code == 202, resp.text
    return resp.json()["run_id"]


def _wait(client, run_id, statuses, timeout=30.0):
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.05)
    raise TimeoutError(f"task {run_id} stuck at {body}")


# ---------------------------------------------------------------- 崩溃恢复 (US-04)

def test_crash_and_recover_no_duplicate_tools(client, monkeypatch):
    """kill Worker 后新 Worker 续跑；幂等表回放已完成工具，不重复执行 (FR-06/07/18)。"""
    from runtime.tools import gateway

    # 统计 get_holdings 实际执行次数
    call_counter = {"n": 0}
    orig_impl = gateway._IMPLS["market-data.get_holdings"]

    def counting_impl(tenant_id, args):
        call_counter["n"] += 1
        return orig_impl(tenant_id, args)

    monkeypatch.setitem(gateway._IMPLS, "market-data.get_holdings", counting_impl)

    # 第一次：在 s2 开头模拟崩溃（s1 已完成并写幂等记录）
    executor_mod.MOCK_CRASH_AT_STEP = "s2"
    run_id = _create(client)
    deadline = time.time() + 15
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body["status"] in ("RUNNING", "PENDING") and body.get("current_step_id") in (None, "s1"):
            break
        time.sleep(0.02)
    # 等崩溃发生：task 卡在 PENDING/RUNNING 且无新 step 推进
    time.sleep(1.0)
    crashed = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
    assert crashed["status"] in ("PENDING", "RUNNING"), crashed  # 未失败、未成功
    s1_count_after_crash = call_counter["n"]
    assert s1_count_after_crash >= 1  # s1 已真实执行过

    # 第二次：新 Worker（新线程）恢复——模拟租约过期后回收重派
    executor_mod.MOCK_CRASH_AT_STEP = None
    _expire_lease(run_id)
    executor_mod.spawn(run_id)
    task = _wait(client, run_id, {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED"})
    assert task["status"] == "SUCCEEDED", task

    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    assert len(steps) == 8 and all(s["status"] == "SUCCEEDED" for s in steps)
    # 关键断言：恢复后 get_holdings 没有再真实执行（幂等回放）
    assert call_counter["n"] == s1_count_after_crash, (
        f"tool re-executed after crash: {s1_count_after_crash} -> {call_counter['n']}"
    )


def test_crash_marks_run_recoverable(client):
    """崩溃后任务留在 PENDING/RUNNING（可被重派），不是 FAILED。"""
    executor_mod.MOCK_CRASH_AT_STEP = "s3"
    try:
        run_id = _create(client)
        time.sleep(1.5)
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        assert body["status"] in ("PENDING", "RUNNING")
    finally:
        executor_mod.MOCK_CRASH_AT_STEP = None
    # 恢复（等崩溃 worker 租约过期）
    _expire_lease(run_id)
    executor_mod.spawn(run_id)
    task = _wait(client, run_id, {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED"})
    assert task["status"] == "SUCCEEDED"


# ---------------------------------------------------------------- fencing token (FR-07)

def test_fencing_rejects_stale_write():
    """旧 Worker 延迟回写被 fencing token 拒绝 (PRD 13.2)。"""
    with SessionLocal() as session:
        run_id = "fence-run-1"
        w1 = new_worker_id()
        lease1 = acquire_lease(session, run_id, "t1", w1)
        token1 = lease1["fencing_token"]

        ok = write_checkpoint(session, run_id, "s1", "t1", token1, {"who": "w1"})
        assert ok["ok"] is True

        # 租约过期回收：w2 接管，token 更大
        release_lease_any(session, run_id)
        w2 = new_worker_id()
        lease2 = acquire_lease(session, run_id, "t1", w2)
        token2 = lease2["fencing_token"]
        assert token2 > token1

        ok2 = write_checkpoint(session, run_id, "s1", "t1", token2, {"who": "w2"})
        assert ok2["ok"] is True and ok2["version"] == 2

        # 旧 Worker w1 延迟回写 -> FENCED
        stale = write_checkpoint(session, run_id, "s1", "t1", token1, {"who": "w1-late"})
        assert stale["ok"] is False and stale["reason"] == "FENCED"

        # w2 校验自己租约仍有效；w1 校验失败
        assert verify_lease(session, run_id, w2, token2) is True
        assert verify_lease(session, run_id, w1, token1) is False


# ---------------------------------------------------------------- 幂等三态 (FR-18)

def test_idempotency_replay_succeeded():
    with SessionLocal() as session:
        run_id = "idem-run-1"
        key = idempotency_key("t1", run_id, "s1", "market-data.get_holdings", "1.0.0", 0,
                              {"customer_id": "c_zhang"})
        assert idem_start(session, key=key, tenant_id="t1", run_id=run_id, step_id="s1",
                          tool_name="market-data.get_holdings", call_index=0, owner_token=1) == "STARTED"
        idem_finish(session, key, 1, result={"holdings": [], "total": 0})
        # 同 key 再次 start -> REPLAY（不重复执行）
        assert idem_start(session, key=key, tenant_id="t1", run_id=run_id, step_id="s1",
                          tool_name="market-data.get_holdings", call_index=0,
                          owner_token=2) == "REPLAY"


def test_idempotency_in_progress_takeover():
    """IN_PROGRESS 占位可被更大 owner_token 接管；小 token 写回被拒 (PRD 13.2)。"""
    with SessionLocal() as session:
        run_id = "idem-run-2"
        key = idempotency_key("t1", run_id, "s1", "market-data.get_risk_level", "1.0.0", 0,
                              {"customer_id": "c_zhang"})
        assert idem_start(session, key=key, tenant_id="t1", run_id=run_id, step_id="s1",
                          tool_name="market-data.get_risk_level", call_index=0, owner_token=5) == "STARTED"
        # 更大 token 接管 -> STARTED
        assert idem_start(session, key=key, tenant_id="t1", run_id=run_id, step_id="s1",
                          tool_name="market-data.get_risk_level", call_index=0,
                          owner_token=6) == "STARTED"
        # 旧 token (5) 写回 -> FENCED
        assert idem_finish(session, key, 5, result={"x": 1})["reason"] == "FENCED"
        # 新 token (6) 写回 -> ok
        assert idem_finish(session, key, 6, result={"risk_level": "balanced"})["ok"] is True


def test_idempotency_failed_resets_for_retry():
    with SessionLocal() as session:
        run_id = "idem-run-3"
        key = idempotency_key("t1", run_id, "s1", "report-search.search", "1.0.0", 0,
                              {"industry": "银行"})
        assert idem_start(session, key=key, tenant_id="t1", run_id=run_id, step_id="s1",
                          tool_name="report-search.search", call_index=0, owner_token=1) == "STARTED"
        idem_finish(session, key, 1, error_code="TOOL_FAILED")
        # FAILED 可重试 -> STARTED（重置占位）
        assert idem_start(session, key=key, tenant_id="t1", run_id=run_id, step_id="s1",
                          tool_name="report-search.search", call_index=0,
                          owner_token=2) == "STARTED"


def test_lease_blocks_second_worker():
    """存活租约阻止第二个 Worker 接管；过期后可回收且 token 递增 (FR-06)。"""
    with SessionLocal() as session:
        run_id = "lease-run-1"
        w1 = new_worker_id()
        lease1 = acquire_lease(session, run_id, "t1", w1, ttl_s=30)
        # 他人持有 -> None
        assert acquire_lease(session, run_id, "t1", new_worker_id(), ttl_s=30) is None
        # 自己重入 -> 续期 + token 递增
        lease1b = acquire_lease(session, run_id, "t1", w1, ttl_s=30)
        assert lease1b["fencing_token"] == lease1["fencing_token"] + 1
        # 过期回收 -> 新 token 更大
        lease = session.session_factory if False else None
        from runtime.orchestrator.reliability import Lease as LeaseModel

        row = session.get(LeaseModel, run_id)
        from runtime.models import utcnow
        from datetime import timedelta

        row.expires_at = utcnow() - timedelta(seconds=1)
        session.commit()
        lease2 = acquire_lease(session, run_id, "t1", new_worker_id(), ttl_s=30)
        assert lease2["fencing_token"] > lease1b["fencing_token"]

def _expire_lease(run_id: str) -> None:
    """模拟租约到期：TTL 过后旧 Worker 的租约可被回收 (FR-06)。"""
    from datetime import timedelta

    from runtime.models import utcnow
    from runtime.orchestrator.reliability import Lease

    with SessionLocal() as session:
        row = session.get(Lease, run_id)
        if row is not None:
            row.expires_at = utcnow() - timedelta(seconds=1)
            session.commit()

