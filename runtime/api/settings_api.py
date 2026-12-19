"""Phase 7 设置 API：LLM 接入可视化配置（仅 admin）。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.db import get_db
from runtime.settings import (apply_settings, current_view, set_settings,
                              test_llm_connection)

router = APIRouter(prefix="/api/v1/settings", tags=["settings"])


@router.get("/llm")
def get_llm_settings(identity: Identity = Depends(get_identity),
                     db: Session = Depends(get_db)):
    if identity.role != "admin":
        raise HTTPException(403, "FORBIDDEN_ROLE")
    return current_view(db)


class LLMSettingsUpdate(BaseModel):
    provider: str | None = None  # mock | real
    base_url: str | None = None
    api_key: str | None = None  # 留空 = 保持现有
    model: str | None = None
    max_tokens: int | None = None
    timeout_s: float | None = None
    thinking: str | None = None  # disabled | enabled
    embedding_dim: int | None = None  # 语义记忆嵌入维度


@router.put("/llm")
def update_llm_settings(body: LLMSettingsUpdate, identity: Identity = Depends(get_identity),
                        db: Session = Depends(get_db)):
    if identity.role != "admin":
        raise HTTPException(403, "FORBIDDEN_ROLE")
    updates = {k: v for k, v in body.model_dump().items() if v is not None}
    if "provider" in updates and updates["provider"] not in ("mock", "real"):
        raise HTTPException(400, "INVALID_PROVIDER")
    applied = set_settings(db, updates, identity.user_id)
    # api_key 不回显明文
    if "api_key" in applied:
        applied["api_key"] = f"***{str(applied['api_key'])[-4:]}"
    return {"ok": True, "applied": applied}


class LLMTestRequest(BaseModel):
    base_url: str | None = None
    api_key: str | None = None  # 留空 = 用当前配置
    model: str | None = None


@router.post("/llm/test")
def test_llm(body: LLMTestRequest, identity: Identity = Depends(get_identity),
             db: Session = Depends(get_db)):
    if identity.role != "admin":
        raise HTTPException(403, "FORBIDDEN_ROLE")
    return test_llm_connection(body.base_url, body.api_key, body.model)
