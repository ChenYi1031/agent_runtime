"""Phase 7 对话规划测试: LLM/mock 规划 -> 场景映射/custom plan -> 任务创建与链路。"""
import time

import pytest

from fastapi.testclient import TestClient

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_admin_1"}


@pytest.fixture()
def client():
    from runtime.api.app import app

    return TestClient(app)


def _wait_terminal(client, run_id: str, timeout=60.0) -> dict:
    deadline = time.time() + timeout
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=T1).json()
        if body["status"] in ("SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "CANCELLED"):
            return body
        time.sleep(0.3)
    return body


def test_chat_requires_analyst_plus(client):
    resp = client.post("/api/v1/chat/messages",
                       headers={"X-Tenant-Id": "t1", "X-User-Id": "t1_intern_1"},
                       json={"content": "你好"})
    assert resp.status_code == 403


def test_chat_answer_and_history(client):
    resp = client.post("/api/v1/chat/messages", headers=T1, json={"content": "你好"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["role"] == "assistant"
    assert body["action"] == "answer"
    assert body["run_id"] is None
    hist = client.get("/api/v1/chat/messages", headers=T1).json()
    assert hist["total"] >= 2
    roles = [m["role"] for m in hist["messages"]]
    assert roles[0] == "user" and roles[-1] == "assistant"


def test_chat_clarify_on_ambiguous(client):
    body = client.post("/api/v1/chat/messages", headers=T1,
                       json={"content": "随便说点什么"}).json()
    assert body["action"] == "clarify"


def test_chat_maps_existing_scenario_and_executes(client):
    body = client.post("/api/v1/chat/messages", headers=T1,
                       json={"content": "给客户 c_zhang 做一次风险复盘"}).json()
    assert body["action"] == "create_task"
    assert body["plan"]["scenario_id"] == "zhang_review_no_business_approval_v1"
    assert body["run_id"]
    task = _wait_terminal(client, body["run_id"])
    assert task["status"] == "SUCCEEDED", task


def test_chat_custom_plan_generates_executable_scenario(client):
    """custom_plan：动态生成 3 步场景 -> 注册 -> 执行到终态（链路可见）。"""
    body = client.post("/api/v1/chat/messages", headers=T1,
                       json={"content": "调研客户 c_05 并生成摘要"}).json()
    assert body["action"] == "custom_plan", body
    assert body["run_id"]
    steps = body["plan"]["steps"]
    assert len(steps) == 3 and {s["type"] for s in steps} == {"tool_call", "llm_generate", "memory_write"}
    task = _wait_terminal(client, body["run_id"])
    assert task["status"] in ("SUCCEEDED", "PARTIAL_SUCCEEDED"), task
    # 一次性模板已注册，链路可查
    detail = client.get(f"/api/v1/tasks/{body['run_id']}", headers=T1).json()
    assert detail["scenario_id"].startswith("chat_")
    step_rows = client.get(f"/api/v1/tasks/{body['run_id']}/steps", headers=T1).json()["steps"]
    assert len(step_rows) == 3


def test_custom_plan_rejects_unregistered_tool(client):
    """LLM 虚构工具 -> fail-closed 拒绝，不执行。"""
    from runtime.chat import planner
    from runtime.db import SessionLocal

    bad = {"action": "custom_plan", "name": "x",
           "steps": [{"step_id": "s1", "type": "tool_call",
                      "tool": "not-a-registered-tool", "params": {}, "depends_on": []}],
           "reply": ""}
    with SessionLocal() as session:
        pytest.raises(Exception, planner._custom_scenario_from_plan, bad, "t1")


def test_custom_plan_injects_approval_gate_for_external_write(client):
    """外部写工具自动前置 approval_gate（FR-48 gate 不可删，fail-closed）。"""
    from runtime.chat import planner

    plan_obj = {"action": "custom_plan", "name": "trade",
                "steps": [
                    {"step_id": "s1", "type": "tool_call", "tool": "market-data.get_holdings",
                     "params": {"customer_id": "{{input.customer_id}}"}, "depends_on": []},
                    {"step_id": "s2", "type": "tool_call", "tool": "trade-executor.execute",
                     "params": {"customer_id": "{{input.customer_id}}"}, "depends_on": ["s1"]},
                ],
                "input": {"customer_id": "c_zhang"}, "reply": ""}
    scenario = planner._custom_scenario_from_plan(plan_obj, "t1")
    types = {s["step_id"]: s["type"] for s in scenario["steps"]}
    assert types["s2_gate"] == "approval_gate"
    assert "s2_gate" in scenario["required_gates"]
    # 依赖链: s1 -> s2_gate -> s2
    s2 = next(s for s in scenario["steps"] if s["step_id"] == "s2")
    assert s2["depends_on"] == ["s2_gate"]
    # input schema 覆盖引用的参数
    assert "customer_id" in scenario["input_schema"]["properties"]
