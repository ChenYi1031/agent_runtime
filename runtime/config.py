"""Runtime configuration (PRD 7: 配置与环境变量分离)."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# .env 自动加载（不进仓库；已设置的环境变量优先）
_ENV_FILE = ROOT / ".env"
if _ENV_FILE.exists():
    for _line in _ENV_FILE.read_text(encoding="utf-8").splitlines():
        _line = _line.strip()
        if _line and not _line.startswith("#") and "=" in _line:
            _k, _, _v = _line.partition("=")
            os.environ.setdefault(_k.strip(), _v.strip())

APP_ENV = os.environ.get("APP_ENV", "dev")  # dev | test | prod
DATABASE_URL = os.environ.get(
    "DATABASE_URL",
    f"sqlite:///{ROOT / 'agent_runtime.db'}",
)
# Phase 2: Postgres default via compose (docker-compose.yml, port 15433)
POSTGRES_URL = os.environ.get(
    "POSTGRES_URL",
    "postgresql+psycopg2://agent_rt:agent_rt_dev@localhost:15433/agent_runtime",
)
SEED_DIR = Path(os.environ.get("SEED_DIR", ROOT / "seed"))

# Phase 0: tenant context via X-Tenant-Id header, dev/test only (FR-50)
DEV_TENANT_HEADER_ENABLED = APP_ENV in ("dev", "test")
DEFAULT_TENANT_ID = "t1"

# Executor wait/poll tuning (used by tests)
EXECUTOR_POLL_INTERVAL_S = float(os.environ.get("EXECUTOR_POLL_INTERVAL_S", "0.05"))
# Optional artificial per-step delay (demo of long tasks / pause-resume tests)
STEP_DELAY_S = float(os.environ.get("STEP_DELAY_S", "0"))
# Lease TTL in seconds (FR-06; PRD 7 可靠性: 默认 30s, 心跳 10s)
LEASE_TTL_S = float(os.environ.get("LEASE_TTL_S", "30"))

# ---- LLM (Phase 1b, FR-09/FR-13) ----------------------------------------
# provider: "mock" (deterministic, no network) | "real" (Anthropic-compatible)
LLM_PROVIDER = os.environ.get("LLM_PROVIDER", "mock")
LLM_BASE_URL = os.environ.get("LLM_BASE_URL", "")
LLM_API_KEY = os.environ.get("LLM_API_KEY", "")
LLM_MODEL = os.environ.get("LLM_MODEL", "")
LLM_TIMEOUT_S = float(os.environ.get("LLM_TIMEOUT_S", "60"))
LLM_MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "8192"))
# "disabled" | "enabled" — thinking 模型的思考预算开关（网关需支持）
LLM_THINKING = os.environ.get("LLM_THINKING", "disabled")

# Phase 7 语义记忆：嵌入维度（pgvector-ready；切换扩展时保持一致）
EMBEDDING_DIM = int(os.environ.get("EMBEDDING_DIM", "64"))
