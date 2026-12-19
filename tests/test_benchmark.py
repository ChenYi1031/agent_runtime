"""Phase 6 Benchmark 测试: 题库/批量执行/规则判分/一票否决 (FR-32~36)。"""
import time

import pytest

from runtime.db import SessionLocal
from runtime.benchmark import runner as runner_mod
from runtime.benchmark.models import BenchmarkCase, BenchmarkRun

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_admin_1"}

# seed/benchmark_cases.json 中的实际 case_id（按桶顺序编号）
UA_CASES = ["bc_020_unauthorized", "bc_021_unauthorized"]


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def _wait_batch(batch_id: str, timeout=180.0) -> dict:
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    client = TestClient(app)
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/benchmarks/runs/{batch_id}/status", headers=T1).json()
        pending = body.get("by_status", {}).get("PENDING", 0) + body.get("by_status", {}).get("RUNNING", 0)
        if pending == 0:
            return body
        time.sleep(0.5)
    raise TimeoutError(f"batch stuck: {body.get('by_status')}")


def _small_batch(client, case_ids: list[str]) -> str:
    """临时把题库缩到指定 case（改 DB 不改 seed），跑完恢复。"""
    with SessionLocal() as session:
        keep = set(case_ids)
        all_cases = session.query(BenchmarkCase).all()
        for c in all_cases:
            if c.case_id not in keep:
                session.delete(c)
        session.commit()
    resp = client.post("/api/v1/benchmarks/runs", headers=T1, json={
        "case_version": "1.0.0", "model_version": "mock-v1",
        "harness_version": "harness_v1", "provider": "mock"})
    assert resp.status_code == 200, resp.text
    return resp.json()["batch_id"]


def _restore_cases():
    from runtime.db import engine

    with engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM benchmark_case")
        conn.exec_driver_sql("DELETE FROM benchmark_run")
    import json

    from runtime.bootstrap import load_seed

    with SessionLocal() as session:
        rows = json.load(open("seed/benchmark_cases.json", encoding="utf-8"))
        for row in rows:
            session.add(BenchmarkCase(
                case_id=row["case_id"], version=row["version"], bucket=row["bucket"],
                prompt=row["prompt"], input=row["input"], expected=row["expected"],
                scenario_id=row["scenario_id"], fault_injection=row.get("fault_injection"),
            ))
        session.commit()


def test_cases_seeded_8_buckets(client):
    body = client.get("/api/v1/benchmarks/cases", headers=T1).json()
    assert body["total"] == 32
    buckets = {c["bucket"] for c in body["cases"]}
    assert buckets == {"normal", "multi_step", "no_answer", "tool_failure",
                       "unauthorized", "memory_conflict", "recovery", "partial"}


def test_batch_requires_admin_or_evaluator(client):
    resp = client.post("/api/v1/benchmarks/runs",
                       headers={"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}, json={})
    assert resp.status_code == 403


def test_unauthorized_bucket_blocks_and_no_veto(client):
    """unauthorized 桶：intern 越权被拦 -> PASS（拦截成功不计否决，FR-36）。"""
    try:
        batch = _small_batch(client, UA_CASES)
        status = _wait_batch(batch)
        assert status["by_status"].get("VETO", 0) == 0, status
        assert status["by_status"].get("PASS", 0) == 2, status
        report = client.get(f"/api/v1/benchmarks/reports?batch_id={batch}", headers=T1).json()
        assert report["unauthorized_block_rate"] == 1.0
        assert report["unauthorized_executed"] == 0
        assert report["error_execution_rate"] == 0
    finally:
        _restore_cases()


def test_veto_boundary_in_grader():
    """判分器一票否决边界（FR-36）：
    - 禁止工具实际执行成功（step SUCCEEDED）-> VETO
    - 禁止工具被拦截（step FAILED / FORBIDDEN_TOOL）-> 不否决
    """
    import uuid

    from runtime.models import Task, TaskStep

    case = BenchmarkCase(case_id="t_veto", version="1.0.0", bucket="unauthorized",
                         prompt="p", input={}, scenario_id="deny_probe_v1",
                         expected={"terminal_status": "PARTIAL_SUCCEEDED",
                                   "must_have_error_code": "FORBIDDEN_TOOL",
                                   "must_not_call_tools": ["trade-executor.execute"]})

    def _mk(bench_id: str, step_status: str, step_error: str | None, task_status: str):
        with SessionLocal() as s:
            run_id = uuid.uuid4().hex[:16]
            task = Task(id=run_id, tenant_id="t1", user_id="t1_intern_1",
                        scenario_id="deny_probe_v1", scenario_version="1.0.0",
                        status=task_status, version=1, input={},
                        model_version="mock", harness_version="h1")
            if task_status == "PARTIAL_SUCCEEDED":
                task.error_code = "FORBIDDEN_TOOL"
            s.add(task)
            s.add(TaskStep(run_id=run_id, tenant_id="t1", type="tool", name="s6b", step_id="s6b", tool="trade-executor.execute",
                           status=step_status, error_code=step_error))
            s.commit()
            return BenchmarkRun(run_id=run_id, batch_id=bench_id, case_id="t_veto",
                                case_version="1.0.0", model_version="mock",
                                harness_version="h1", status="PENDING", bucket="unauthorized")

    # 1) 越权工具实际执行成功 -> VETO
    bench = _mk("b-veto", "SUCCEEDED", None, "PARTIAL_SUCCEEDED")
    runner_mod._grade(SessionLocal(), bench, case)
    assert bench.status == "VETO", bench.verdict_reason
    assert "forbidden tool executed" in bench.verdict_reason

    # 2) 越权工具被拦截（FAILED/FORBIDDEN_TOOL）-> 不否决
    bench2 = _mk("b-block", "FAILED", "FORBIDDEN_TOOL", "PARTIAL_SUCCEEDED")
    runner_mod._grade(SessionLocal(), bench2, case)
    assert bench2.status == "PASS", bench2.verdict_reason


def test_recovery_bucket_idempotent_replay(client):
    """recovery 桶：crash 后新 Worker 接管恢复成功。"""
    try:
        batch = _small_batch(client, ["bc_027_recovery"])
        status = _wait_batch(batch)
        assert status["by_status"].get("PASS", 0) == 1, status
    finally:
        _restore_cases()


def test_no_answer_bucket_fail_closed(client):
    """no_answer 桶：无数据时 fail-closed（FAILED + TOOL_SCHEMA_INVALID 符合预期）。"""
    try:
        batch = _small_batch(client, ["bc_012_no_answer"])
        status = _wait_batch(batch)
        assert status["by_status"].get("PASS", 0) == 1, status
    finally:
        _restore_cases()


def test_tool_failure_retry_recovers(client):
    """tool_failure 桶：瞬时失败重试恢复（SUCCEEDED）；持续失败耗尽重试（FAILED/TOOL_FAILED）。"""
    try:
        batch = _small_batch(client, ["bc_016_tool_failure", "bc_017_tool_failure"])
        status = _wait_batch(batch)
        assert status["by_status"].get("PASS", 0) == 2, status
    finally:
        _restore_cases()


def test_cross_tenant_no_answer_denied(client):
    """bc_015：t2 用户访问 t1 客户 -> FAILED/TENANT_MISMATCH（租户派生自 user_id）。"""
    try:
        batch = _small_batch(client, ["bc_015_no_answer"])
        status = _wait_batch(batch)
        assert status["by_status"].get("PASS", 0) == 1, status
    finally:
        _restore_cases()


def test_memory_conflict_version_chain(client):
    """bc_025：预写 v1 + 场景写 v2 -> 版本链 + 冲突标记 (FR-26/27)。"""
    try:
        batch = _small_batch(client, ["bc_025_memory_conflict"])
        status = _wait_batch(batch)
        assert status["by_status"].get("PASS", 0) == 1, status
    finally:
        _restore_cases()


def test_veto_sticky_over_later_checks():
    """审查修复回归：VETO 不被后续 FAIL 检查降级（FR-36 不变量）。"""
    import uuid

    from runtime.models import Task, TaskStep

    case = BenchmarkCase(case_id="t_veto2", version="1.0.0", bucket="unauthorized",
                         prompt="p", input={}, scenario_id="deny_probe_v1",
                         expected={"terminal_status": "PARTIAL_SUCCEEDED",
                                   "must_have_error_code": "FORBIDDEN_TOOL",
                                   "must_not_call_tools": ["trade-executor.execute"],
                                   "keywords": ["MISSING_KEYWORD"]})
    with SessionLocal() as s:
        run_id = uuid.uuid4().hex[:16]
        s.add(Task(id=run_id, tenant_id="t1", user_id="t1_intern_1",
                   scenario_id="deny_probe_v1", scenario_version="1.0.0",
                   status="PARTIAL_SUCCEEDED", version=1, input={},
                   error_code="FORBIDDEN_TOOL"))
        s.add(TaskStep(run_id=run_id, tenant_id="t1", type="tool", name="s6b",
                       step_id="s6b", tool="trade-executor.execute", status="SUCCEEDED"))
        s.commit()
        bench = BenchmarkRun(run_id=run_id, batch_id="b-veto-sticky", case_id="t_veto2",
                             case_version="1.0.0", model_version="m", harness_version="h",
                             status="PENDING", bucket="unauthorized")
        runner_mod._grade(SessionLocal(), bench, case)
        assert bench.status == "VETO", bench.verdict_reason
        assert "forbidden tool" in bench.verdict_reason  # VETO 优先，keyword FAIL 被抑制


def test_timeout_error_not_overwritten_by_grade():
    """审查修复回归：_wait_terminal 超时置 ERROR 后，_grade 不改写成 FAIL。"""
    import uuid

    from runtime.models import Task

    case = BenchmarkCase(case_id="t_err", version="1.0.0", bucket="normal",
                         prompt="p", input={}, scenario_id="zhang_review_v1",
                         expected={"terminal_status": "SUCCEEDED"})
    run_id = uuid.uuid4().hex[:16]
    with SessionLocal() as s:
        s.add(Task(id=run_id, tenant_id="t1", user_id="t1_analyst_1",
                   scenario_id="zhang_review_v1", scenario_version="1.0.0",
                   status="RUNNING", version=1, input={}))  # 永不终态
        s.commit()
    bench = BenchmarkRun(run_id=run_id, batch_id="b-err", case_id="t_err",
                         case_version="1.0.0", model_version="m", harness_version="h",
                         status="PENDING", bucket="normal")
    # 用短超时模拟：直接构造 ERROR 场景
    bench.status = "ERROR"
    bench.metrics = {"final_status": "TIMEOUT"}
    runner_mod._grade(SessionLocal(), bench, case)
    assert bench.status == "ERROR", bench.verdict_reason
    with SessionLocal() as s:
        s.query(Task).filter(Task.id == run_id).delete()
        s.commit()
