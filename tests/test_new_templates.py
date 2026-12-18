"""换模板不改代码 (FR-47 / Phase 1a DoD): 3 个新模板端到端跑通."""
import pytest


T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def _run(client, scenario_id, input_data, user_id="t1_analyst_1", timeout=20.0):
    import time

    resp = client.post("/api/v1/tasks", headers=T1, json={
        "user_id": user_id, "scenario_id": scenario_id, "input": input_data})
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body["status"] in ("SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "WAITING_APPROVAL"):
            return run_id, body
        time.sleep(0.05)
    raise TimeoutError(f"{scenario_id} stuck: {body}")


def test_contract_review_runs(client):
    run_id, body = _run(client, "contract_review_v1", {"industry": "银行"})
    assert body["status"] == "SUCCEEDED", body
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    assert len(steps) == 6 and all(s["status"] == "SUCCEEDED" for s in steps)
    # 数组下标插值生效：s2 拿到了 s1 检索到的第一个 report
    s2 = next(s for s in steps if s["step_id"] == "s2")
    assert s2["output"]["report_id"].startswith("r")
    # 结构化输出带降级元数据
    s3 = next(s for s in steps if s["step_id"] == "s3")
    assert s3["output"]["parse_level"] in ("raw_parse", "json_repair")


def test_ticket_triage_runs_with_memory_read(client):
    run_id, body = _run(client, "ticket_triage_v1", {"customer_id": "c_zhang"})
    assert body["status"] == "SUCCEEDED", body
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    s1 = next(s for s in steps if s["step_id"] == "s1")
    assert s1["output"]["total"] >= 0  # memory_read 查不到返回空，不报错
    s3 = next(s for s in steps if s["step_id"] == "s3")
    assert s3["output"]["ticket_type"] and s3["output"]["priority"]


def test_data_report_runs_and_persists_report(client):
    from runtime.db import SessionLocal
    from runtime.models import Report

    run_id, body = _run(client, "data_report_v1", {"customer_id": "c_zhang"})
    assert body["status"] == "SUCCEEDED", body
    with SessionLocal() as session:
        reports = session.query(Report).filter(Report.run_id == run_id).all()
        assert len(reports) >= 1  # report 落库（s5 report_draft）
        assert all(r.executed is False for r in reports)


def test_templates_are_data_only(client):
    """FR-47: 新模板无需改代码即可执行 —— loader/executor 均由模板驱动。"""
    from runtime.db import SessionLocal
    from runtime.scenarios.loader import load_and_validate

    with SessionLocal() as session:
        for sid in ("contract_review_v1", "ticket_triage_v1", "data_report_v1"):
            scenario = load_and_validate(session, sid)
            assert scenario["steps"]
