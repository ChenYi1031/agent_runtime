"""Phase 2 reliability models: checkpoint / idempotency (PRD 10.2)."""
from datetime import datetime

from sqlalchemy import DateTime, Integer, JSON, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from runtime.db import Base
from runtime.models import utcnow


class Checkpoint(Base):
    """只存最新 (PK run_id, step_id)；version 为 CAS 版本号，fencing_token 单调递增。

    恢复流程 (PRD 8.3-2): 新 Worker 先读 version/fencing_token，校验自己的
    token 更大再 CAS 写入；旧 Worker 延迟回写被 `fencing_token <=` 拒绝。
    """
    __tablename__ = "checkpoint"
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    step_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    fencing_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    owner_token: Mapped[str] = mapped_column(String(64), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class IdempotencyRecord(Base):
    """幂等三态表 (FR-18): SUCCEEDED 回放 / IN_PROGRESS 占位 / FAILED 可重试。

    owner_token 单调递增（租约代次），更大 token 可接管 IN_PROGRESS 占位，
    崩溃后不永久卡死 (PRD 13.2)。
    """
    __tablename__ = "idempotency_record"
    idempotency_key: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_id: Mapped[str] = mapped_column(String(64), nullable=False)
    tool_name: Mapped[str] = mapped_column(String(128), nullable=False)
    call_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # IN_PROGRESS/SUCCEEDED/FAILED
    owner_token: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    result_json: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Lease(Base):
    """租约 (FR-06): Worker 持 lease 执行 run；心跳续期；过期回收重派。

    fencing_token 在每次 acquire/refresh 时递增，是旧 Worker 回写的否决凭据。
    """
    __tablename__ = "lease"
    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    owner_id: Mapped[str] = mapped_column(String(64), nullable=False)  # worker id
    fencing_token: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
