"""Runtime configuration (PRD 7: 配置与环境变量分离)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

APP_ENV = os.environ.get("APP_ENV", "dev")  # dev | test | prod
DATABASE_URL = os.environ.get("DATABASE_URL", f"sqlite:///{ROOT / 'agent_runtime.db'}")
SEED_DIR = Path(os.environ.get("SEED_DIR", ROOT / "seed"))

# Phase 0: tenant context via X-Tenant-Id header, dev/test only (FR-50)
DEV_TENANT_HEADER_ENABLED = APP_ENV in ("dev", "test")
DEFAULT_TENANT_ID = "t1"

# Executor wait/poll tuning (used by tests)
EXECUTOR_POLL_INTERVAL_S = float(os.environ.get("EXECUTOR_POLL_INTERVAL_S", "0.05"))
# Optional artificial per-step delay (demo of long tasks / pause-resume tests)
STEP_DELAY_S = float(os.environ.get("STEP_DELAY_S", "0"))
