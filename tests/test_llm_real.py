"""真实 LLM smoke 测试：LLM_PROVIDER=real（.env 提供凭证）时执行，否则跳过。"""
import pytest

from runtime import config

pytestmark = pytest.mark.skipif(not config.LLM_API_KEY,
                                reason="no LLM_API_KEY in .env; offline runs skip real-LLM tests")

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}


@pytest.fixture(autouse=True)
def _real_provider(monkeypatch):
    """本文件强制 real provider；其余测试统一 mock。"""
    from runtime import config as runtime_config

    monkeypatch.setattr(runtime_config, "LLM_PROVIDER", "real")


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def _run(client, scenario_id, input_data, timeout=240.0):
    import time

    resp = client.post("/api/v1/tasks", headers=T1, json={
        "user_id": "t1_analyst_1", "scenario_id": scenario_id, "input": input_data})
    assert resp.status_code == 202, resp.text
    run_id = resp.json()["run_id"]
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body["status"] in ("SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "WAITING_APPROVAL"):
            return run_id, body
        time.sleep(0.1)
    raise TimeoutError(f"stuck: {body}")


def test_llm_call_smoke():
    from runtime.llm.client import call_llm

    out = call_llm("只输出 JSON。", '输出 {"ok": true} 这个 JSON 对象。')
    assert out["text"].strip()
    assert out["usage"]["input_tokens"] > 0
    print(f"\nLLM model={out['model']} usage={out['usage']}")


def test_ticket_triage_with_real_llm(client):
    """llm_generate 走真实 LLM：任务成功、token 记账 > 0。"""
    from runtime.db import SessionLocal
    from runtime.models import Task

    run_id, body = _run(client, "ticket_triage_v1", {"customer_id": "c_zhang"})
    assert body["status"] == "SUCCEEDED", body
    with SessionLocal() as session:
        task = session.get(Task, run_id)
        assert task.tokens_in + task.tokens_out > 0
        print(f"\ntokens_in={task.tokens_in} tokens_out={task.tokens_out}")


def test_zhang_full_flow_with_real_llm_stops_at_gate(client):
    """real LLM 下完整 zhang 流程仍停 s6b 审批 gate，且 s6a executed 强制 False。"""
    run_id, body = _run(client, "zhang_review_v1", {"customer_id": "c_zhang"})
    assert body["status"] == "WAITING_APPROVAL", body
    steps = client.get(f"/api/v1/tasks/{run_id}/steps", headers=T1).json()["steps"]
    s6a = next(s for s in steps if s["step_id"] == "s6a")
    assert s6a["output"]["executed"] is False  # PRD 8.3-10 安全兜底
    assert s6a["output"].get("draft_digest")
