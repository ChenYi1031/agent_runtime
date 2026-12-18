"""Test fixtures: isolated temp SQLite DB, seeded once per session."""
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
os.environ.setdefault("APP_ENV", "test")
# 单元/流程测试统一用 mock provider（不依赖网络）；test_llm_real.py 显式切 real
os.environ["LLM_PROVIDER"] = "mock"
_TEST_DB = ROOT / ".pytest_tmp" / "test_agent_runtime.db"
_TEST_DB.parent.mkdir(exist_ok=True)
os.environ["DATABASE_URL"] = f"sqlite:///{_TEST_DB.as_posix()}"

from fastapi.testclient import TestClient  # noqa: E402

from runtime.api.app import app  # noqa: E402
from runtime.db import SessionLocal  # noqa: E402
from runtime.models import ScenarioTemplate  # noqa: E402

T1 = {"X-Tenant-Id": "t1"}
T2 = {"X-Tenant-Id": "t2"}


def wait_status(client: TestClient, run_id: str, statuses: set[str], timeout: float = 15.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f"/api/v1/tasks/{run_id}", headers=T1)
        body = resp.json()
        if body.get("status") in statuses:
            return body
        time.sleep(0.05)
    raise TimeoutError(f"task {run_id} did not reach {statuses}, last={body}")


@pytest.fixture(scope="session", autouse=True)
def _seeded_app():
    from runtime.bootstrap import run_bootstrap

    # fresh DB per pytest session
    if _TEST_DB.exists():
        _TEST_DB.unlink()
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
