"""Phase 5 SSE 测试: 实时流 / Last-Event-ID 补发 / run+tenant 不串 (FR-41/46)。"""
import json
import time

import pytest

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}
T2 = {"X-Tenant-Id": "t2", "X-User-Id": "t2_analyst_1"}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def _create_and_wait(client, scenario="zhang_review_no_business_approval_v1", headers=T1):
    resp = client.post("/api/v1/tasks", headers=headers, json={
        "scenario_id": scenario, "input": {"customer_id": "c_zhang"}})
    run_id = resp.json()["run_id"]
    deadline = time.time() + 30
    body = {}
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run_id}", headers=headers).json()
        if body["status"] in ("SUCCEEDED", "FAILED", "PARTIAL_SUCCEEDED", "WAITING_APPROVAL"):
            return run_id, body
        time.sleep(0.1)
    raise TimeoutError(body)


def _parse_sse(text: str):
    events = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        entry = {}
        for line in block.split("\n"):
            if line.startswith("id: "):
                entry["id"] = int(line[4:])
            elif line.startswith("event: "):
                entry["event"] = line[7:]
            elif line.startswith("data: "):
                entry["data"] = json.loads(line[6:])
        if entry and "id" in entry:  # stream_end 无 seq id，跳过
            events.append(entry)
    return events


def test_stream_replays_full_history(client):
    """SSE 首连回放全部历史事件（含 checkpoint_saved / tool_call 等）。"""
    run_id, body = _create_and_wait(client)
    resp = client.get(f"/api/v1/tasks/{run_id}/stream", headers=T1)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/event-stream")
    events = _parse_sse(resp.text)
    assert events, "no events streamed"
    ids = [e["id"] for e in events]
    assert ids == sorted(ids) and ids[0] == 1
    types = {e["event"] for e in events}
    assert "task_created" in types and "step_completed" in types
    assert "checkpoint_saved" in types  # Phase 2 事件可见（链路视图数据源）


def test_stream_resume_from_last_event_id(client):
    """断线重连按 Last-Event-ID 补发，exclusive (PRD 13.2)。"""
    run_id, _ = _create_and_wait(client)
    # 先拿全量，取中间位置
    full = _parse_sse(client.get(f"/api/v1/tasks/{run_id}/stream", headers=T1).text)
    mid = full[len(full) // 2]["id"]
    # 从 mid 续传
    resp = client.get(f"/api/v1/tasks/{run_id}/stream", headers={**T1, "Last-Event-ID": str(mid)})
    resumed = _parse_sse(resp.text)
    assert resumed, "no resumed events"
    assert resumed[0]["id"] == mid + 1  # exclusive
    remaining = {e["id"] for e in full if e["id"] > mid}
    assert {e["id"] for e in resumed} == remaining


def test_stream_cross_tenant_404(client):
    run_id, _ = _create_and_wait(client)
    resp = client.get(f"/api/v1/tasks/{run_id}/stream", headers=T2)
    assert resp.status_code == 404
