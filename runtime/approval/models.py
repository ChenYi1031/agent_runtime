"""Phase 3 approval ORM models (PRD 10.2 approval / approval_token)."""
from datetime import datetime

from sqlalchemy import DateTime, Integer, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from runtime.db import Base
from runtime.models import utcnow


class Approval(Base):
    """审批单：s6b gate interrupt 生成；四眼 + 角色校验。"""
    __tablename__ = "approval"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_id: Mapped[str] = mapped_column(String(64), nullable=False)
    approval_type: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    tool_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    frozen_args: Mapped[dict | None] = mapped_column(JSON, nullable=True)  # FR-55 参数冻结
    args_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    draft_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    draft_ref: Mapped[str | None] = mapped_column(Text, nullable=True)
    requester_id: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    required_approver_role: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    approval_policy: Mapped[str] = mapped_column(String(32), nullable=False, default="FAIL_ON_REJECT")
    replan_count: Mapped[int] = mapped_column(Integer, default=0)
    max_replan: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApprovalToken(Base):
    """一次性短时令牌（除 consumed_at 外 NOT NULL；原子消费见 service.consume_token_atomic）。"""
    __tablename__ = "approval_token"
    token_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    approval_id: Mapped[str] = mapped_column(String(64), nullable=False)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False)
    step_id: Mapped[str] = mapped_column(String(64), nullable=False)
    requester_id: Mapped[str] = mapped_column(String(64), nullable=False)
    approver_id: Mapped[str] = mapped_column(String(64), nullable=False)
    required_approver_role: Mapped[str] = mapped_column(String(32), nullable=False)
    args_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    draft_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    signature: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="issued")  # issued/consumed/expired
    issued_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def to_dict(self) -> dict:
        return {
            "token_id": self.token_id, "approval_id": self.approval_id,
            "run_id": self.run_id, "step_id": self.step_id,
            "status": self.status, "consumed_at": self.consumed_at,
        }
