"""Pydantic schemas for the Phase 0 task API."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class TaskCreate(BaseModel):
    user_id: str | None = None  # Phase 3: 缺省取身份 user_id
    scenario_id: str
    scenario_version: str | None = None
    model_version: str = "mock-v1"
    harness_version: str = "harness_v1"
    input: dict = Field(default_factory=dict)


class TaskOut(BaseModel):
    run_id: str
    tenant_id: str
    user_id: str
    scenario_id: str
    scenario_version: str
    status: str
    version: int
    current_step_id: str | None
    model_version: str
    harness_version: str
    error_code: str | None
    created_at: datetime
    updated_at: datetime
