"""Test fixtures: isolated DB (Postgres test db, SQLite fallback), seeded once per session."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Must run BEFORE any runtime import: config reads env at import time.
# Load .env (LLM credentials etc.) if present — never committed to the repo.
_ENV_FILE = ROOT / ".env"
if _ENV_FILE.exists():
    for line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip())
os.environ["APP_ENV"] = "test"
# 单元/流程测试统一用 mock provider（不依赖网络）；test_llm_real.py 显式切 real
os.environ["LLM_PROVIDER"] = "mock"

# 测试专用 Postgres 库（隔离 dev 数据）；无 Docker 时 SQLite 兜底
_TEST_PG_URL = "postgresql+psycopg2://agent_rt:agent_rt_dev@localhost:15433/agent_runtime_test"
_FALLBACK_DB = ROOT / ".pytest_tmp" / "test_agent_runtime.db"
_FALLBACK_DB.parent.mkdir(exist_ok=True)
try:
    import psycopg2  # noqa: F401

    psycopg2.connect(
        "host=localhost port=15433 dbname=agent_runtime_test user=agent_rt password=agent_rt_dev",
        connect_timeout=3,
    ).close()
    os.environ["DATABASE_URL"] = _TEST_PG_URL
    _USING_PG = True
except Exception:  # noqa: BLE001
    os.environ["DATABASE_URL"] = f"sqlite:///{_FALLBACK_DB.as_posix()}"
    _USING_PG = False

from fastapi.testclient import TestClient  # noqa: E402

from runtime.db import SessionLocal  # noqa: E402

T1 = {"X-Tenant-Id": "t1", "X-User-Id": "t1_analyst_1"}
T2 = {"X-Tenant-Id": "t2", "X-User-Id": "t2_analyst_1"}


def wait_status(client: TestClient, run_id: str, statuses: set[str], timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f"/api/v1/tasks/{run_id}", headers=T1)
        body = resp.json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.05)
    raise TimeoutError(f"task {run_id} did not reach {statuses}, last={body}")


def _reset_db() -> None:
    """Drop all tables and recreate + seed (works on both PG and SQLite)."""
    from runtime.db import Base, engine, init_db

    if _USING_PG:
        with engine.connect() as conn:
            conn.exec_driver_sql(
                "DO $$ DECLARE r RECORD; BEGIN "
                "FOR r IN (SELECT tablename FROM pg_tables WHERE schemaname='public') LOOP "
                "EXECUTE 'DROP TABLE IF EXISTS public.' || quote_ident(r.tablename) || ' CASCADE'; "
                "END LOOP; END $$;"
            )
            conn.commit()
    else:
        if _FALLBACK_DB.exists():
            _FALLBACK_DB.unlink()
    init_db()


@pytest.fixture(scope="session", autouse=True)
def _seeded_app():
    from runtime.bootstrap import run_bootstrap

    _reset_db()
    run_bootstrap()

    # test-only scenario: intern calls a write tool mid-flow (mock deny path)
    with SessionLocal() as session:
        from tests.scenario_fixtures import insert_deny_probe

        insert_deny_probe(session)
    yield


@pytest.fixture()
def client() -> TestClient:
    from runtime.api.app import app

    return TestClient(app)
