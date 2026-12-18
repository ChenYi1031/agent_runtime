"""Phase 1a catalog APIs: 角色裁剪工具列表 (FR-11)、注册、场景、Harness 配置 (FR-09)."""
import pytest


T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_admin_1"}
T2 = {"X-Tenant-Id": "t2", "X-User-Id": "t2_analyst_1"}


@pytest.fixture()
def client():
    from fastapi.testclient import TestClient
    from runtime.api.app import app

    return TestClient(app)


def test_tools_filtered_by_role_intern(client):
    body = client.get("/api/v1/tools", params={"user_id": "t1_intern_1"}, headers=T1).json()
    names = {t["tool_name"] for t in body["tools"]}
    assert body["role"] == "intern"
    assert "trade-executor.execute" not in names  # FR-11: intern prompt 不含写工具
    assert "market-data.get_holdings" in names


def test_tools_analyst_sees_require_approval_marker(client):
    body = client.get("/api/v1/tools", params={"user_id": "t1_analyst_1"}, headers=T1).json()
    by_name = {t["tool_name"]: t for t in body["tools"]}
    assert by_name["trade-executor.execute"]["acl_action"] == "require_approval"


def test_tools_unknown_user_403(client):
    assert client.get("/api/v1/tools", params={"user_id": "nope"}, headers=T1).status_code == 403


def test_tools_cross_tenant_user_403(client):
    # t1 租户上下文查 t2 用户 -> 403
    assert client.get("/api/v1/tools", params={"user_id": "t2_analyst_1"}, headers=T1).status_code == 403


def test_admin_registers_tool_then_visible(client):
    resp = client.post("/api/v1/tools/register", headers=T1, json={
        "user_id": "t1_admin_1", "tool_name": "kb-search.query", "version": "1.0.0",
        "side_effect": "read", "owner": "platform",
        "input_schema": {"type": "object", "required": ["q"], "properties": {"q": {"type": "string"}}},
    })
    assert resp.status_code == 200, resp.text
    body = client.get("/api/v1/tools", params={"user_id": "t1_admin_1"}, headers=T1).json()
    assert any(t["tool_name"] == "kb-search.query" for t in body["tools"])


def test_register_duplicate_version_409(client):
    payload = {"user_id": "t1_admin_1", "tool_name": "dup-tool.x", "version": "1.0.0",
               "side_effect": "read", "owner": "platform"}
    assert client.post("/api/v1/tools/register", headers=T1, json=payload).status_code == 200
    assert client.post("/api/v1/tools/register", headers=T1, json=payload).status_code == 409


def test_register_requires_admin(client):
    resp = client.post("/api/v1/tools/register", headers=T1, json={
        "user_id": "t1_analyst_1", "tool_name": "evil.tool", "version": "1.0.0",
        "side_effect": "read", "owner": "x"})
    assert resp.status_code == 403


def test_scenarios_list_has_five(client):
    body = client.get("/api/v1/scenarios", headers=T1).json()
    ids = {s["scenario_id"] for s in body["scenarios"]}
    assert {"zhang_review_no_business_approval_v1", "zhang_review_v1",
            "contract_review_v1", "ticket_triage_v1", "data_report_v1"} <= ids


def test_harness_configs_default_and_upsert(client):
    body = client.get("/api/v1/harness/configs", headers=T1).json()
    v1 = next(c for c in body["configs"] if c["name"] == "harness_v1")
    assert set(v1["layers"]) == {"context_assembly", "tool_exposure", "loop_budget",
                                 "guardrail", "parse_degradation", "observability"}
    # admin 新建版本
    resp = client.post("/api/v1/harness/configs", headers=T1, json={
        "user_id": "t1_admin_1", "name": "harness_v1", "version": "1.1.0",
        "config": {"name": "harness_v1", "version": "1.1.0", "layers": {"loop_budget": {"max_steps": 50}}}})
    assert resp.status_code == 200, resp.text
    # 重复版本 409
    resp2 = client.post("/api/v1/harness/configs", headers=T1, json={
        "user_id": "t1_admin_1", "name": "harness_v1", "version": "1.1.0", "config": {}})
    assert resp2.status_code == 409
    # 非 admin 403
    resp3 = client.post("/api/v1/harness/configs", headers=T1, json={
        "user_id": "t1_evaluator_1", "name": "harness_v1", "version": "2.0.0", "config": {}})
    assert resp3.status_code == 403
