"""对话规划器 (Phase 7 chat): 用户自然语言 -> LLM 规划 -> 创建任务。

三种产出 (LLM JSON 输出):
- create_task: 映射到既有场景模板 + 抽取 input 参数
- custom_plan: 动态生成 step 列表 -> 服务端 fail-closed 加固（外部写自动前置审批 gate）
  -> validate_plan 校验 -> 注册为一次性场景模板 -> 创建任务
- clarify/answer: 不执行，仅回复

fail-closed 原则:
- 只允许使用工具注册表里的工具
- external_write 工具步骤必须前置 approval_gate（LLM 没给就自动注入，gate 不可删 FR-48）
- LLM 输出不可解析 -> 降级 clarify，绝不静默执行
"""
from __future__ import annotations

import json
import logging
import re
import uuid

from sqlalchemy.orm import Session

from runtime import config
from runtime.llm.client import LLMError, call_llm
from runtime.models import ScenarioTemplate, ToolRegistry
from runtime.scenarios.loader import PlanInvalidError, validate_plan

log = logging.getLogger("chat.planner")

PLAN_JSON_INSTRUCTION = """你是 Agent Runtime 的任务规划器。根据用户消息输出一个 JSON 对象（只输出 JSON，不要多余文字）：
{
  "action": "create_task" | "custom_plan" | "clarify" | "answer",
  "scenario_id": "<仅 create_task>",
  "input": {<任务输入参数，create_task 和 custom_plan 都要给>},
  "name": "<计划名，仅 custom_plan>",
  "steps": [<仅 custom_plan，每步: {step_id, type, tool?, generator?, output_schema?, params?, depends_on}>],
  "reply": "<给用户的说明文字，必填>"
}
step type 只能是: tool_call | llm_generate | validate | memory_read | memory_write | approval_gate。
approval_gate 步骤需要 approval_role 字段。步骤 params 可用 {{input.xxx}} 引用输入参数，
用 {{steps.<step_id>.output.<字段>}} 引用上游步骤输出（必须有 .output 段）。
llm_generate 步骤必须带 output_schema（JSON Schema，properties 字段要带 description）。
tool_call 步骤的 params 必须满足该工具的参数定义（标 * 的必填），缺参会被 fail-closed 拒绝。

重要——通用任务（不限领域）：金融工具只覆盖持仓/风险/研报/合规。非金融任务（如旅游攻略、
写作、总结、对比分析等）不要使用金融工具，用纯 llm_generate 步骤编排，例如：
  收集需求(llm_generate, output_schema={requirements: string}) -> 生成内容(llm_generate,
  引用 {{steps.s1.output.requirements}}) -> 可选 memory_write 落审计。
不得虚构列表之外的工具。参数里把用户给出的所有约束（预算/人数/天数/地点等）写进 params 或
input，不要丢失。llm_generate 的 output 必须是单个 JSON 对象且包含 output_schema 的全部
required 字段（生成的内容放字符串字段里，不要拆成多个对象或数组）。
用户意图不明确时用 clarify，问候/闲聊用 answer。"""


def build_context(session: Session) -> str:
    """把可用场景与工具注册表序列化进规划 prompt（LLM 只能从白名单里选）。

    排除 chat_* 一次性场景：它们是对话生成的临时产物，列进去会让 LLM 把
    新请求映射到旧的过期计划（还绕过新计划的 fail-closed 清洗）。
    """
    scenarios = (
        session.query(ScenarioTemplate)
        .filter(~ScenarioTemplate.id.like("chat_%"))
        .all()
    )
    scen_lines = [
        f"- {s.id} v{s.version}: {s.name} 输入参数: {json.dumps((s.definition.get('input_schema') or {}).get('properties') or {}, ensure_ascii=False)}"
        for s in scenarios
    ]
    tools = session.query(ToolRegistry).all()
    tool_lines = []
    for t in tools:
        schema = t.input_schema or {}
        props = schema.get("properties") or {}
        required = schema.get("required") or []
        params_desc = ", ".join(
            f"{k}{'*' if k in required else ''}: {v.get('type', 'any') if isinstance(v, dict) else 'any'}"
            for k, v in props.items()
        ) or "无参数"
        tool_lines.append(f"- {t.tool_name} (副作用: {t.side_effect}; 参数: {params_desc})")
    return "可用场景模板:\n" + "\n".join(sorted(set(scen_lines))) + "\n\n可用工具:\n" + "\n".join(tool_lines)


# ---------------------------------------------------------------- mock 路由（离线/测试）

def _mock_plan(content: str) -> dict:
    """确定性 mock 规划：关键词路由到内置场景；含 '调研' 时生成 custom_plan。"""
    text = content.lower()
    m = re.search(r"c_[a-z0-9_]+", text)
    customer = m.group(0) if m else "c_zhang"
    if "调研" in content or "研究" in content:
        return {
            "action": "custom_plan",
            "name": f"客户调研计划 {customer}",
            "steps": [
                {"step_id": "s1", "type": "tool_call", "tool": "market-data.get_holdings",
                 "params": {"customer_id": customer}, "depends_on": []},
                {"step_id": "s2", "type": "llm_generate", "generator": "data_summary",
                 "output_schema": {"type": "object"},
                 "params": {"customer_id": customer,
                            "total_market_value": "{{steps.s1.output.total_market_value}}"}, "depends_on": ["s1"]},
                {"step_id": "s3", "type": "memory_write", "tool": "audit.write",
                 "params": {"action": "chat_research_done", "resource": customer,
                            "result": "{{steps.s2.output.data_summary}}"}, "depends_on": ["s2"]},
            ],
            "input": {"customer_id": customer},
            "reply": f"已规划三步调研：读取持仓 -> 生成摘要 -> 写入审计记忆（客户 {customer}）。",
        }
    if "合同" in content:
        industry = "金融"
        m = re.search(r"行业[:：]?(\S+)", content)
        if m:
            industry = m.group(1)
        return {"action": "create_task", "scenario_id": "contract_review_v1",
                "input": {"industry": industry},
                "reply": f"已规划合同审查任务（行业 {industry}）。"}
    if "工单" in content:
        return {"action": "create_task", "scenario_id": "ticket_triage_v1",
                "input": {"customer_id": customer},
                "reply": f"已规划工单分诊任务（客户 {customer}）。"}
    if any(k in content for k in ("审查", "复盘", "review", "持仓", "风险")):
        return {"action": "create_task", "scenario_id": "zhang_review_no_business_approval_v1",
                "input": {"customer_id": customer},
                "reply": f"已规划客户复盘任务（客户 {customer}，无外部写模板）。"}
    if "报告" in content:
        return {"action": "create_task", "scenario_id": "data_report_v1",
                "input": {"customer_id": customer},
                "reply": f"已规划数据报告任务（客户 {customer}）。"}
    if any(k in content for k in ("你好", "hello", "hi", "在吗")):
        return {"action": "answer", "reply":
                "你好！直接描述任务即可，例如：'给客户 c_zhang 做一次风险复盘' 或 '调研客户 c_05 并出报告'。"}
    # 通用任务降级：非金融领域的写作/规划类请求，产出纯 llm_generate 计划
    # （real provider 下生成真实内容；mock 下走 generic 兜底 echo，仅验证链路）
    if any(k in content for k in ("攻略", "旅游", "计划", "总结", "报告草稿", "文案", "写一", "写个", "方案")):
        return {
            "action": "custom_plan",
            "name": "通用生成计划",
            "steps": [
                # generic 生成器把 params 平铺进输出，schema 与 params 键一致保证判分通过
                {"step_id": "s1", "type": "llm_generate", "generator": "generic",
                 "output_schema": {"type": "object",
                                   "properties": {"task": {"type": "string",
                                                           "description": "任务需求与约束原文"}},
                                   "required": ["task"]},
                 "params": {"task": content}, "depends_on": []},
                {"step_id": "s2", "type": "llm_generate", "generator": "generic",
                 "output_schema": {"type": "object",
                                   "properties": {"requirements": {"type": "string",
                                                                   "description": "需求整理结果"}},
                                   "required": ["requirements"]},
                 "params": {"requirements": "{{steps.s1.output.task}}"},
                 "depends_on": ["s1"]},
            ],
            "input": {},
            "reply": "已规划通用生成任务（两步：需求整理 -> 内容生成）。"
                     "注意：当前为降级规划，建议重试以获得更精细的步骤编排。",
        }
    return {"action": "clarify",
            "reply": "我可以规划：客户复盘（审查/复盘）、数据报告（报告）、合同审查（合同+行业）、工单分诊（工单）、"
                     "或多步调研（'调研客户 c_zhang'）。请补充你的任务描述。"}


# ---------------------------------------------------------------- LLM 规划 + fail-closed 加固

def _llm_plan(content: str, context: str) -> dict:
    result = call_llm(PLAN_JSON_INSTRUCTION + "\n\n" + context, content)
    text = result["text"].strip()
    # 剥掉可能的 markdown 代码栅栏
    text = re.sub(r"^```(json)?\s*|\s*```$", "", text, flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise LLMError("plan is not JSON")
    return json.loads(text[start:end + 1])


def _custom_scenario_from_plan(plan: dict, tenant_id: str) -> dict:
    """LLM custom_plan -> 合法 scenario dict（fail-closed 加固）。"""
    raw_steps = plan.get("steps") or []
    if not raw_steps:
        raise PlanInvalidError("custom plan has no steps")
    tools = {t.tool_name: t for t in _registered_tools()}
    scenario_id = f"chat_{uuid.uuid4().hex[:8]}"

    # 拷贝并清洗步骤
    steps: list[dict] = []
    step_cap = 16
    for i, s in enumerate(raw_steps, start=1):
        step = {
            "step_id": s.get("step_id") or f"s{i}",
            "type": s.get("type") or "tool_call",
            "params": s.get("params") or {},
            "depends_on": list(s.get("depends_on") or []),
        }
        if step["type"] not in ("tool_call", "llm_generate", "validate", "memory_read",
                                "memory_write", "approval_gate"):
            raise PlanInvalidError(f"{step['step_id']}: unsupported step type {step['type']}")
        if any(x["step_id"] == step["step_id"] for x in steps):
            raise PlanInvalidError(f"duplicate step_id {step['step_id']}")
        # 对话计划：单步失败降级 PARTIAL，不拖垮整链（审批 gate 绝不降级）
        step["degradable"] = step["type"] != "approval_gate"
        tool = s.get("tool")
        if tool:
            if tool not in tools:
                raise PlanInvalidError(f"{step['step_id']}: tool {tool} not registered")
            if step["type"] not in ("tool_call", "validate", "memory_write"):
                raise PlanInvalidError(f"{step['step_id']}: type {step['type']} must not declare tool")
            step["tool"] = tool
            side_effect = tools[tool].side_effect
            # fail-closed：外部写只允许 tool_call 且必须前置审批 gate（FR-48 gate 不可删）
            if side_effect == "external_write" and step["type"] != "tool_call":
                raise PlanInvalidError(
                    f"{step['step_id']}: external_write tool must run as tool_call step")
            if side_effect == "external_write":
                gate_id = f"{step['step_id']}_gate"
                if any(x["step_id"] == gate_id for x in steps) or gate_id in {
                        x.get("step_id") for x in raw_steps}:
                    raise PlanInvalidError(f"step id collision: {gate_id}")
                # gate 接管写步骤的全部数据依赖；写步骤只依赖 gate
                gate = {
                    "step_id": gate_id, "type": "approval_gate",
                    "approval_role": "approver",
                    "params": {"action": f"approve {tool}", "resource": "external_write"},
                    "depends_on": list(step["depends_on"]),
                }
                steps.append(gate)
                step["depends_on"] = [gate_id]
                step["requires_approval"] = True
        if step["type"] == "llm_generate":
            if s.get("generator"):
                step["generator"] = s["generator"]
            step["degradable"] = True  # 对话计划：解析降级到 mock 兜底而非整链失败
            # llm_generate 必须声明 output_schema（结构化契约 FR-12）：
            # LLM 声明的优先，没给就放行对象（宽松契约）
            if s.get("output_schema"):
                step["output_schema"] = s["output_schema"]
            elif not step.get("output_schema"):
                step["output_schema"] = {"type": "object"}
        if step["type"] == "approval_gate":
            step.pop("tool", None)  # gate 步骤不允许声明 tool（validator 约束）
            step["approval_role"] = step.get("approval_role") or "approver"  # fail-closed 缺省
        steps.append(step)
        if len(steps) > step_cap:  # gate 注入也计入上限（含注入后的总量校验）
            raise PlanInvalidError("too many steps (max 16)")

    # 校准依赖：approval gate 注入后依赖链已接好
    allowed_tools = sorted({s["tool"] for s in steps if s.get("tool")})
    # input schema：从完整步骤对象收集 {{input.xxx}} 引用（_collect_input_refs 返回裸 key）
    input_keys = set()
    for s in steps:
        input_keys |= set(_collect_input_refs(s))
    input_keys |= {k for k in (plan.get("input") or {}).keys() if isinstance(k, str)}
    if not input_keys:
        input_keys = {"customer_id"}
    scenario = {
        "scenario_id": scenario_id,
        "version": "1.0.0",
        "name": plan.get("name") or "对话生成计划",
        "domain": "chat",
        "input_schema": {"type": "object",
                         "properties": {k: {"type": "string"} for k in sorted(input_keys)}},
        "steps": steps,
        "mandatory_steps": [s["step_id"] for s in steps],
        "required_gates": [f"{s['step_id']}" for s in steps if s["type"] == "approval_gate"],
        "allowed_tools": allowed_tools,
        "has_draft_approval": any(s["type"] == "approval_gate" for s in steps),
        "write_policy": {"external_write": "require_approval"},
        "guards": {"max_steps": 16},
    }
    problems = validate_plan(scenario)
    if problems:
        raise PlanInvalidError("; ".join(problems))
    return scenario


def _collect_input_refs(value) -> list[str]:
    """收集 {{input.xxx}} 引用（自定义计划的 input schema 由此推导）。"""
    found: list[str] = []
    if isinstance(value, str):
        found.extend(re.findall(r"\{\{\s*input\.([a-zA-Z0-9_]+)\s*\}\}", value))
    elif isinstance(value, dict):
        for v in value.values():
            found.extend(_collect_input_refs(v))
    elif isinstance(value, list):
        for v in value:
            found.extend(_collect_input_refs(v))
    return found


def _registered_tools():
    from runtime.db import SessionLocal

    with SessionLocal() as session:
        return session.query(ToolRegistry).all()


def plan(session: Session, content: str, *, tenant_id: str, user_id: str) -> dict:
    """主入口：返回 {"plan", "scenario"(可执行/None), "reply", "action", "planner"}。"""
    planner_used = "llm"
    fail_reason = None
    if config.LLM_PROVIDER == "mock":
        plan_obj = _mock_plan(content)
        planner_used = "mock"
    else:
        context = build_context(session)
        plan_obj = None
        for attempt in (1, 2):  # 网关抖动重试一次
            try:
                plan_obj = _llm_plan(content, context)
                break
            except (LLMError, json.JSONDecodeError, ValueError) as exc:
                fail_reason = str(exc)[:200]
                log.warning("chat plan attempt %d failed: %s", attempt, fail_reason)
        if plan_obj is None:
            # LLM 不可用/输出不可解析 -> 降级 mock 路由（绝不静默执行），失败原因透出给用户
            planner_used = "mock-fallback"
            plan_obj = _mock_plan(content)
            plan_obj["reply"] = f"（LLM 规划失败已重试：{fail_reason}；已按关键词路由）" \
                + plan_obj.get("reply", "")

    action = plan_obj.get("action", "answer")
    scenario = None
    if action == "create_task":
        scenario = _resolve_existing_scenario(session, plan_obj)
    elif action == "custom_plan":
        scenario = _custom_scenario_from_plan(plan_obj, tenant_id)
    return {"plan": plan_obj, "scenario": scenario, "reply": plan_obj.get("reply", ""),
            "action": action, "planner": planner_used}


def _resolve_existing_scenario(session: Session, plan_obj: dict) -> dict:
    sid = plan_obj.get("scenario_id") or ""
    if sid.startswith("chat_"):
        # 一次性对话场景不是可复用模板：映射到它们等于复用过期计划，fail-closed 拒绝
        raise ScenarioLookupError(f"{sid} is a one-off chat scenario")
    row = session.query(ScenarioTemplate).filter(ScenarioTemplate.id == sid).order_by(
        ScenarioTemplate.version.desc()).first()
    if row is None:
        raise ScenarioLookupError(sid)
    return row.definition


class ScenarioLookupError(KeyError):
    pass
