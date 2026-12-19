"""Benchmark ORM models (PRD 10.2 benchmark_case / benchmark_run)."""
from datetime import datetime

from sqlalchemy import JSON, DateTime, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from runtime.db import Base
from runtime.models import utcnow


class BenchmarkCase(Base):
    """题库（PRD 15）：分桶、版本冻结；expected 为判分契约。"""
    __tablename__ = "benchmark_case"
    __table_args__ = (UniqueConstraint("case_id", "version", name="uk_bench_case_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(16), nullable=False, default="1.0.0")
    bucket: Mapped[str] = mapped_column(String(32), nullable=False)  # 8 桶 (FR-32)
    prompt: Mapped[str] = mapped_column(String(512), nullable=False)
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    expected: Mapped[dict] = mapped_column(JSON, default=dict)
    scenario_id: Mapped[str] = mapped_column(String(128), nullable=False)
    fault_injection: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    frozen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow)


class BenchmarkRun(Base):
    """批次执行记录：绑定 case×model×harness 配置；同 batch 同配置唯一 (FR-33)。"""
    __tablename__ = "benchmark_run"
    __table_args__ = (UniqueConstraint("batch_id", "case_id", "case_version", "model_version",
                                       "harness_version", name="uk_bench_batch_config"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, default="t1", index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)  # 关联的 task run_id
    batch_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    case_id: Mapped[str] = mapped_column(String(64), nullable=False)
    case_version: Mapped[str] = mapped_column(String(16), nullable=False)
    model_version: Mapped[str] = mapped_column(String(64), nullable=False)
    harness_version: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_versions: Mapped[dict] = mapped_column(JSON, default=dict)
    kb_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    judge_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    # PENDING/RUNNING/PASS/FAIL/ERROR/VETO
    verdict_reason: Mapped[str | None] = mapped_column(String(512), nullable=True)
    bucket: Mapped[str] = mapped_column(String(32), nullable=False)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)  # duration_s, tokens, tool_calls...
    trace_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
