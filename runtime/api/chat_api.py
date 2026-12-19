"""Phase 7 对话规划 API: POST/GET /api/v1/chat/messages。"""
from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.chat import planner
from runtime.db import get_db
from runtime.models import ChatMessage, ScenarioTemplate, Task
from runtime.orchestrator import events as events_mod
from runtime.orchestrator import executor
from runtime.scenarios.loader import PlanInvalidError

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


class ChatCreate(BaseModel):
    content: str


def _out(msg: ChatMessage) -> dict:
    return {
        "id": msg.id, "role": msg.role, "content": msg.content,
        "plan": msg.plan, "run_id": msg.run_id, "action": msg.action,
        "created_at": msg.created_at.isoformat() if msg.created_at else None,
    }


@router.post("/messages", status_code=201)
def send_message(body: ChatCreate, identity: Identity = Depends(get_identity),
                 db: Session = Depends(get_db)):
    if identity.role not in ("admin", "analyst", "evaluator"):
        raise HTTPException(403, "FORBIDDEN_ROLE")
    content = (body.content or "").strip()
    if not content:
        raise HTTPException(400, "EMPTY_MESSAGE")

    user_msg = ChatMessage(tenant_id=identity.tenant_id, user_id=identity.user_id,
                           role="user", content=content)
    db.add(user_msg)
    db.commit()

    try:
        result = planner.plan(db, content, tenant_id=identity.tenant_id, user_id=identity.user_id)
    except (PlanInvalidError, planner.ScenarioLookupError) as exc:
        # 规划失败也要给用户可读的回复（fail-closed 不静默）
        reason = getattr(exc, "reason", None) or str(exc)
        assistant = ChatMessage(tenant_id=identity.tenant_id, user_id=identity.user_id,
                                role="assistant", content=f"计划校验未通过：{reason}",
                                action="plan_rejected", plan=None)
        db.add(assistant)
        db.commit()
        return _out(assistant)

    run_id = None
    scenario = result["scenario"]
    if scenario is not None:
        missing = _validate_plan_input(scenario, result["plan"].get("input") or {})
        if missing:
            # 计划引用了输入但没给值：fail-closed，不拿编造的客户执行
            assistant = ChatMessage(
                tenant_id=identity.tenant_id, user_id=identity.user_id, role="assistant",
                content=f"计划缺少输入参数 {sorted(missing)}，请补充后重试。",
                plan=result["plan"], action="plan_rejected")
            db.add(assistant)
            db.commit()
            return _out(assistant)
        run_id = _create_task_from_plan(db, identity, result, scenario)

    assistant = ChatMessage(tenant_id=identity.tenant_id, user_id=identity.user_id,
                            role="assistant", content=result["reply"] or "已创建任务。",
                            plan=result["plan"], action=result["action"], run_id=run_id)
    db.add(assistant)
    db.commit()
    return _out(assistant)


def _validate_plan_input(scenario: dict, plan_input: dict) -> set[str]:
    """计划步骤引用的 {{input.x}} 必须有对应值，否则返回缺失键集合。"""
    from runtime.chat.planner import _collect_input_refs

    refs = set()
    for step in scenario.get("steps") or []:
        refs |= set(_collect_input_refs(step))
    return {k for k in refs if not str(plan_input.get(k, "")).strip()}


def _create_task_from_plan(db: Session, identity: Identity, result: dict, scenario: dict) -> str:
    """把规划产出的 scenario 落库（custom_plan 注册一次性模板）并创建任务。"""
    if result["action"] == "custom_plan":
        db.add(ScenarioTemplate(
            id=scenario["scenario_id"], version=scenario["version"],
            name=scenario["name"], domain=scenario.get("domain", "chat"),
            definition=scenario, mandatory_steps=scenario["mandatory_steps"],
            required_gates=scenario.get("required_gates") or [],
            allowed_tools=scenario["allowed_tools"],
            write_policy=scenario.get("write_policy") or {},
        ))
        db.commit()

    run_id = uuid.uuid4().hex[:16]
    task_input = result["plan"].get("input") or {"customer_id": "c_zhang"}
    task = Task(
        id=run_id, tenant_id=identity.tenant_id, user_id=identity.user_id,
        scenario_id=scenario["scenario_id"], scenario_version=scenario["version"],
        status="PENDING", version=0, input=task_input,
        model_version="mock-v1", harness_version="harness_v1",
    )
    db.add(task)
    db.commit()
    events_mod.append_event(db, identity.tenant_id, run_id, "task_created",
                            payload={"scenario_id": scenario["scenario_id"],
                                     "planner": "chat", "user_id": identity.user_id})
    executor.spawn(run_id)
    return run_id


@router.get("/messages")
def list_messages(limit: int = 50, identity: Identity = Depends(get_identity),
                  db: Session = Depends(get_db)):
    rows = (
        db.query(ChatMessage)
        .filter(ChatMessage.tenant_id == identity.tenant_id,
                ChatMessage.user_id == identity.user_id)
        .order_by(ChatMessage.id.desc())
        .limit(min(limit, 200))
        .all()
    )
    return {"total": len(rows), "messages": [_out(m) for m in reversed(rows)]}
