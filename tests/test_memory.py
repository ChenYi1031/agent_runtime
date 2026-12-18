"""Phase 4 记忆测试: 版本链/冲突标记/tenant 隔离/管理 API (FR-27~31)。"""
import time

import pytest

from runtime.db import SessionLocal
from runtime.memory.service import search_memories, supersede, write_memory

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}
T2 = {"X-Tenant-Id": "t2", "X-User-Id": "t2_analyst_1"}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def test_write_creates_version_chain():
    """同实体+属性写入两次：v1 被 superseded，v2 有效 (FR-28)。"""
    with SessionLocal() as session:
        r1 = write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                          entity="c_zhang", attribute="risk_preference",
                          content="客户偏好平衡型配置，接受中等波动")
        assert r1["conflict"] is False and r1["version"] == 1
        r2 = write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                          entity="c_zhang", attribute="risk_preference",
                          content="客户偏好平衡型配置，接受中等波动，可小幅加仓")
        assert r2["version"] == 2 and r2["conflict"] is False  # 相似内容不算冲突
        rows = search_memories(session, tenant_id="t1", entity="c_zhang",
                               attribute="risk_preference")
        assert len(rows) == 1 and rows[0].version == 2  # 默认只取最新有效版本
        # 历史版本仍可查（不物理删除）
        from runtime.models import Memory

        old = session.get(Memory, r1["memory_id"])
        assert old.superseded_by == r2["memory_id"]


def test_conflict_marks_and_supersedes():
    """内容语义冲突：旧版标记 conflict + superseded (FR-28)。"""
    with SessionLocal() as session:
        write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                     entity="c_zhang", attribute="liquidity_needs",
                     content="客户短期无大额资金需求")
        r2 = write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                          entity="c_zhang", attribute="liquidity_needs",
                          content="客户下月需赎回大额资金用于购房")
        assert r2["conflict"] is True
        rows = search_memories(session, tenant_id="t1", entity="c_zhang",
                               attribute="liquidity_needs")
        assert rows[0].conflict is True  # 冲突标记带到最新版，进入人工确认队列


def test_cross_tenant_memory_invisible():
    """跨租户记忆不可见 (FR-30)。"""
    with SessionLocal() as session:
        write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                     entity="c_zhang", attribute="secret_note",
                     content="t1 独有记忆内容")
        rows_t2 = search_memories(session, tenant_id="t2", entity="c_zhang",
                                  attribute="secret_note")
        assert rows_t2 == []


def test_supersede_soft_delete():
    with SessionLocal() as session:
        r = write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                         entity="c_tmp", attribute="note", content="临时记忆")
        result = supersede(session, r["memory_id"], "tester")
        assert result["ok"] is True
        assert search_memories(session, tenant_id="t1", entity="c_tmp") == []


def test_memory_api_crud_and_tenant(client):
    # 写入
    resp = client.post("/api/v1/memories", headers=T1, json={
        "entity": "c_zhang", "attribute": "communication_pref",
        "content": "客户偏好微信沟通，工作日白天响应快"})
    assert resp.status_code == 200
    # 列表可见
    rows = client.get("/api/v1/memories", headers=T1,
                      params={"entity": "c_zhang"}).json()["memories"]
    assert any(m["attribute"] == "communication_pref" for m in rows)
    # t2 看不到
    rows_t2 = client.get("/api/v1/memories", headers=T2,
                         params={"entity": "c_zhang"}).json()["memories"]
    assert not any(m["attribute"] == "communication_pref" for m in rows_t2)
    # 编辑 -> v2
    memory_id = next(m["memory_id"] for m in rows if m["attribute"] == "communication_pref")
    resp = client.patch(f"/api/v1/memories/{memory_id}", headers=T1,
                        json={"content": "客户偏好电话沟通"})
    assert resp.status_code == 200 and resp.json()["version"] == 2
    # 历史可查
    hist = client.get(f"/api/v1/memories/{memory_id}/history", headers=T1).json()
    assert len(hist["history"]) == 2
    # 软失效
    resp = client.patch(f"/api/v1/memories/{memory_id}", headers=T1, json={"supersede": True})
    assert resp.status_code == 200


def test_second_run_uses_history_memory(client):
    """第二次任务检索到第一次写入的记忆 (FR-27 / PRD 13.1)。"""
    H1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}
    # 第一次任务（写入 s8 记忆）
    resp = client.post("/api/v1/tasks", headers=H1, json={
        "scenario_id": "zhang_review_no_business_approval_v1",
        "input": {"customer_id": "c_zhang"}})
    run1 = resp.json()["run_id"]
    deadline = time.time() + 30
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run1}", headers=H1).json()
        if body["status"] in ("SUCCEEDED", "FAILED", "PARTIAL_SUCCEEDED"):
            break
        time.sleep(0.1)
    assert body["status"] == "SUCCEEDED"
    # ticket_triage 的 s1 memory_read 能查到该记忆
    resp = client.post("/api/v1/tasks", headers=H1, json={
        "scenario_id": "ticket_triage_v1", "input": {"customer_id": "c_zhang"}})
    run2 = resp.json()["run_id"]
    deadline = time.time() + 30
    while time.time() < deadline:
        body = client.get(f"/api/v1/tasks/{run2}", headers=H1).json()
        if body["status"] in ("SUCCEEDED", "FAILED", "PARTIAL_SUCCEEDED"):
            break
        time.sleep(0.1)
    assert body["status"] == "SUCCEEDED"
    steps = client.get(f"/api/v1/tasks/{run2}/steps", headers=H1).json()["steps"]
    s1 = next(s for s in steps if s["step_id"] == "s1")
    assert s1["output"]["total"] >= 1  # 检索到历史记忆


# ---------------------------------------------------- Phase 7 语义检索 (pgvector-ready)

def test_semantic_search_ranks_relevant_first():
    """语义相似度排序：无关内容 importance 高也排不过语义命中（cosine 0.7 权重）。"""
    from runtime.memory.service import search_memories, write_memory
    from runtime.db import SessionLocal
    from runtime.models import Memory

    with SessionLocal() as s:
        s.query(Memory).filter(Memory.entity == "sem_test").delete()
        s.commit()
        lo = write_memory(s, tenant_id="t1", user_id="t1_analyst_1", entity="sem_test",
                          attribute="a1", content="客户偏好保守型理财产品，厌恶波动", importance=0.4)
        hi = write_memory(s, tenant_id="t1", user_id="t1_analyst_1", entity="sem_test",
                          attribute="a2", content="完全无关的内容比如午餐吃了面条", importance=0.95)
        assert lo["version"] == 1 and hi["version"] == 1

        rows = search_memories(s, tenant_id="t1", entity="sem_test",
                               semantic="客户的风险偏好如何？偏好稳健理财", top_k=2)
        assert rows[0].attribute == "a1", rows[0].content
        # embedding 已写入
        assert rows[0].embedding and len(rows[0].embedding) == 64

        # 无 semantic 时回退 importance 排序
        rows2 = search_memories(s, tenant_id="t1", entity="sem_test", top_k=2)
        assert rows2[0].attribute == "a2"


def test_cosine_handles_missing_embedding():
    from runtime.memory.embeddings import cosine

    assert cosine(None, [1.0]) == 0.0
    assert cosine([1.0, 0.0], [1.0, 0.0]) == 1.0
    assert cosine([1.0, 0.0], [0.0, 1.0]) == 0.0
