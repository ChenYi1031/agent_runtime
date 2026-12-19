"""Phase 7 设置 API 测试: admin 权限 / 热更新 / 打码 / 连通测试 mock 行为 / benchmark 选桶选题。"""
import pytest

from fastapi.testclient import TestClient

T1_ADMIN = {"X-Tenant-Id": "t1", "X-User-Id": "t1_admin_1"}
T1_ANALYST = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}


@pytest.fixture()
def client():
    from runtime.api.app import app

    return TestClient(app)


@pytest.fixture()
def clean_settings():
    from runtime.db import SessionLocal
    from runtime.models import AppSetting
    from runtime import config

    yield
    with SessionLocal() as s:
        s.query(AppSetting).filter(AppSetting.key.in_(
            ("provider", "model", "timeout_s", "max_tokens"))).delete(synchronize_session=False)
        s.commit()
    # 恢复 conftest 强制的 mock（防热更新污染其他测试）
    config.LLM_PROVIDER = "mock"


def test_settings_admin_only(client):
    assert client.get("/api/v1/settings/llm", headers=T1_ANALYST).status_code == 403
    assert client.get("/api/v1/settings/llm", headers=T1_ADMIN).status_code == 200
    assert client.put("/api/v1/settings/llm", headers=T1_ANALYST,
                      json={"model": "x"}).status_code == 403


def test_settings_view_masks_key(client):
    body = client.get("/api/v1/settings/llm", headers=T1_ADMIN).json()
    assert body["api_key"]["source"] == "env"
    assert body["provider"]["value"] == "mock"  # conftest 强制
    if body["api_key"]["value"]:
        assert body["api_key"]["value"].startswith("***")


def test_settings_hot_update_and_apply(client, clean_settings):
    resp = client.put("/api/v1/settings/llm", headers=T1_ADMIN,
                      json={"timeout_s": 42, "max_tokens": 777})
    assert resp.status_code == 200, resp.text
    assert resp.json()["applied"]["timeout_s"] == 42.0
    assert resp.json()["applied"]["max_tokens"] == 777

    from runtime import config

    assert config.LLM_TIMEOUT_S == 42.0 and config.LLM_MAX_TOKENS == 777
    # GET 显示来源为 db
    body = client.get("/api/v1/settings/llm", headers=T1_ADMIN).json()
    assert body["timeout_s"]["source"] == "db"

    # 保存后重启进程也能生效（apply_settings 从 DB 读）
    from runtime.settings import apply_settings
    from runtime.db import SessionLocal

    config.LLM_TIMEOUT_S = 60.0  # 模拟重启后 env 默认
    with SessionLocal() as s:
        assert apply_settings(s) >= 2
    assert config.LLM_TIMEOUT_S == 42.0


def test_settings_invalid_provider_rejected(client, clean_settings):
    resp = client.put("/api/v1/settings/llm", headers=T1_ADMIN, json={"provider": "bogus"})
    assert resp.status_code == 400


def test_llm_test_connection_mock_provider(client):
    """测试连通端点存在且权限正确（mock 下 provider 检查不触发真实请求）。"""
    resp = client.post("/api/v1/settings/llm/test", headers=T1_ANALYST, json={})
    assert resp.status_code == 403


def test_benchmark_run_with_bucket_selection(client):
    """按桶选题：只跑 unauthorized 2 条。"""
    from runtime.db import SessionLocal
    from runtime.benchmark.models import BenchmarkRun

    resp = client.post("/api/v1/benchmarks/runs", headers=T1_ADMIN, json={
        "case_version": "1.0.0", "buckets": ["unauthorized"],
        "model_version": "mock-v1", "provider": "mock"})
    assert resp.status_code == 200, resp.text
    n = resp.json()["cases"]
    assert 0 < n <= 5
    batch = resp.json()["batch_id"]
    with SessionLocal() as s:
        rows = s.query(BenchmarkRun).filter(BenchmarkRun.batch_id == batch).all()
        assert all(r.bucket == "unauthorized" for r in rows)


def test_benchmark_run_with_case_ids(client):
    from runtime.db import SessionLocal
    from runtime.benchmark.models import BenchmarkRun

    resp = client.post("/api/v1/benchmarks/runs", headers=T1_ADMIN, json={
        "case_version": "1.0.0", "case_ids": ["bc_020_unauthorized"],
        "model_version": "mock-v1", "provider": "mock"})
    assert resp.status_code == 200
    assert resp.json()["cases"] == 1
    batch = resp.json()["batch_id"]
    with SessionLocal() as s:
        row = s.query(BenchmarkRun).filter(BenchmarkRun.batch_id == batch).first()
        assert row.case_id == "bc_020_unauthorized"


def test_benchmark_empty_selection_rejected(client):
    resp = client.post("/api/v1/benchmarks/runs", headers=T1_ADMIN, json={
        "case_version": "1.0.0", "case_ids": ["nonexistent_case"],
        "model_version": "mock-v1", "provider": "mock"})
    assert resp.status_code == 400
