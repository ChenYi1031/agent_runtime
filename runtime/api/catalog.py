"""Phase 1a catalog APIs: tools (role-scoped), scenarios, harness configs (PRD 9.1 Phase 1)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from runtime.api.deps import get_tenant
from runtime.db import get_db
from runtime.models import HarnessConfig, ScenarioTemplate, ToolRegistry, User
from runtime.tools import acl as acl_mod

router = APIRouter(prefix="/api/v1", tags=["catalog"])


def _require_role(db: Session, user_id: str, tenant_id: str, allowed: set[str]) -> User:
    user = db.get(User, user_id)
    if user is None or user.tenant_id != tenant_id:
        raise HTTPException(403, "FORBIDDEN_ROLE")
    if user.role not in allowed:
        raise HTTPException(403, "FORBIDDEN_ROLE")
    return user


@router.get("/tools")
def list_visible_tools(user_id: str, tenant_id: str = Depends(get_tenant), db: Session = Depends(get_db)):
    """当前角色可见工具 (FR-14/FR-11): 按 ACL 裁剪，deny 的工具不返回。"""
    user = db.get(User, user_id)
    if user is None or user.tenant_id != tenant_id:
        raise HTTPException(403, "FORBIDDEN_ROLE")
    tools = db.query(ToolRegistry).order_by(ToolRegistry.tool_name).all()
    visible = []
    for tool in tools:
        decision = acl_mod.evaluate_acl(db, tenant_id, user.role, tool.tool_name)
        if decision == acl_mod.DENY:
            continue  # 进 prompt 前过滤，deny 工具不暴露 (FR-11)
        visible.append({
            "tool_name": tool.tool_name, "version": tool.version,
            "side_effect": tool.side_effect, "owner": tool.owner,
            "acl_action": decision, "timeout_s": tool.timeout_s,
            "input_schema": tool.input_schema,
        })
    return {"role": user.role, "tools": visible, "total": len(visible)}


class ToolRegisterBody(BaseModel):
    user_id: str
    tool_name: str
    version: str = Field(..., pattern=r"^\d+\.\d+\.\d+$")
    side_effect: str
    owner: str
    timeout_s: int = 30
    business_key: str | None = None
    input_schema: dict = Field(default_factory=dict)
    output_schema: dict = Field(default_factory=dict)


@router.post("/tools/register")
def register_tool(body: ToolRegisterBody, tenant_id: str = Depends(get_tenant), db: Session = Depends(get_db)):
    """注册 MCP/Skill 工具 (FR-14)。Phase 1a 仅 admin。"""
    _require_role(db, body.user_id, tenant_id, allowed={"admin"})
    if body.side_effect not in {"none", "read", "system_internal", "business_internal", "external_write"}:
        raise HTTPException(400, "INVALID_SIDE_EFFECT")
    existing = (
        db.query(ToolRegistry)
        .filter(ToolRegistry.tool_name == body.tool_name, ToolRegistry.version == body.version)
        .first()
    )
    if existing is not None:
        raise HTTPException(409, "TOOL_VERSION_EXISTS")
    row = ToolRegistry(
        tool_name=body.tool_name, version=body.version, side_effect=body.side_effect,
        owner=body.owner, timeout_s=body.timeout_s, business_key=body.business_key,
        input_schema=body.input_schema, output_schema=body.output_schema,
    )
    db.add(row)
    db.commit()
    return {"tool_name": row.tool_name, "version": row.version, "registered": True}


@router.get("/scenarios")
def list_scenarios(tenant_id: str = Depends(get_tenant), db: Session = Depends(get_db)):
    rows = db.query(ScenarioTemplate).order_by(ScenarioTemplate.id).all()
    return {
        "scenarios": [
            {"scenario_id": r.id, "version": r.version, "name": r.name, "domain": r.domain,
             "step_count": len((r.definition or {}).get("steps", [])),
             "has_draft_approval": (r.definition or {}).get("has_draft_approval", False),
             "required_gates": r.required_gates}
            for r in rows
        ]
    }


@router.get("/harness/configs")
def list_harness_configs(tenant_id: str = Depends(get_tenant), db: Session = Depends(get_db)):
    rows = db.query(HarnessConfig).order_by(HarnessConfig.name, HarnessConfig.version).all()
    return {
        "configs": [
            {"name": r.name, "version": r.version,
             "layers": sorted((r.config or {}).get("layers", {}).keys())}
            for r in rows
        ]
    }


class HarnessUpsertBody(BaseModel):
    user_id: str
    name: str
    version: str = Field(..., pattern=r"^\d+\.\d+\.\d+$")
    config: dict


@router.post("/harness/configs")
def create_harness_config(body: HarnessUpsertBody, tenant_id: str = Depends(get_tenant), db: Session = Depends(get_db)):
    """新建 Harness 版本 (FR-09)。Phase 1a 仅 admin；配置带版本号可被 Benchmark 引用。"""
    _require_role(db, body.user_id, tenant_id, allowed={"admin"})
    existing = (
        db.query(HarnessConfig)
        .filter(HarnessConfig.name == body.name, HarnessConfig.version == body.version)
        .first()
    )
    if existing is not None:
        raise HTTPException(409, "HARNESS_VERSION_EXISTS")
    row = HarnessConfig(name=body.name, version=body.version, config=body.config)
    db.add(row)
    db.commit()
    return {"name": row.name, "version": row.version, "created": True}
