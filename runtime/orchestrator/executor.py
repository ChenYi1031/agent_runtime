"""Phase 0 step executor: in-process background thread, step-at-a-time.

Responsibilities (PRD Phase 0 DoD):
- scenario-driven execution (no hardcoded steps, FR-47);
- variable interpolation with fail-closed on unresolved refs (PRD 5.4);
- s6a mock draft with executed=false + recomputable draft_digest (PRD 5.5);
- s6b approval gate -> freeze + approval row + WAITING_APPROVAL;
- pause/cancel observed at step boundaries (FR-03);
- FORBIDDEN_TOOL degrades to PARTIAL_SUCCEEDED (FR-08);
- report finalize at s7 (FR-49): no-approval template -> final/executed=false.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from datetime import timezone
from typing import Any

from sqlalchemy.orm import Session

from runtime import config
from runtime.db import SessionLocal
from runtime.approval.models import Approval
from runtime.models import Report, Task, TaskStep, utcnow
from runtime.orchestrator import events as events_mod
from runtime.orchestrator.reliability_ops import (acquire_lease, new_worker_id,
                                             release_lease, verify_lease, write_checkpoint)
from runtime.orchestrator.state_machine import DEGRADABLE_ERROR_CODES, cas_transition
from runtime.scenarios.loader import load_template, topological_order
from runtime.tools import gateway
from runtime.tools.gateway import ToolError
from runtime.tools.normalize import args_digest
from runtime.llm.client import LLMError, call_llm
from runtime.tools.structured import LowConfidenceParse, parse_structured

log = logging.getLogger("executor")

VAR_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.\[\]]+)\s*\}\}")
# path 片段：name 或 name[idx]（数组下标，如 steps.s1.output.reports[0].report_id）
_PART_RE = re.compile(r"^([A-Za-z0-9_]+)((?:\[\d+\])*)$")

_active_threads: set[str] = set()
_lock = threading.Lock()

# Phase 2 crash-simulation hooks (tests set these; PRD 12.2 MOCK_CRASH_AT_STEP)
MOCK_CRASH_AT_STEP: str | None = None
WORKER_ID: str | None = None


class WorkerCrashSimulated(Exception):
    """模拟 Worker 崩溃：中断当前 run_task 线程，任务停在步骤边界。"""


    def __init__(self, run_id: str, step_id: str):
        super().__init__(f"simulated worker crash at {run_id}/{step_id}")
        self.run_id = run_id
        self.step_id = step_id


class UnresolvedVariable(Exception):
    def __init__(self, path: str):
        super().__init__(f"unresolved variable: {path}")
        self.path = path
        self.code = "TOOL_SCHEMA_INVALID"


def interpolate(params: Any, context: dict) -> Any:
    """Resolve {{input.x}} / {{steps.sX.output.y}}; unresolved -> fail-closed.

    A string that is exactly one variable keeps the referenced value's type
    (e.g. lists pass through); embedded variables are stringified.
    """
    def resolve(path: str) -> Any:
        node: Any = context
        for part in path.split("."):
            match = _PART_RE.match(part)
            if not match or not isinstance(node, dict) or match.group(1) not in node:
                raise UnresolvedVariable(path)
            node = node[match.group(1)]
            for index in re.findall(r"\[(\d+)\]", match.group(2) or ""):
                if not isinstance(node, list) or int(index) >= len(node):
                    raise UnresolvedVariable(path)
                node = node[int(index)]
        if node is None:
            raise UnresolvedVariable(path)
        return node

    def walk(value: Any) -> Any:
        if isinstance(value, str):
            match = VAR_RE.fullmatch(value.strip())
            if match:
                return resolve(match.group(1))
            return VAR_RE.sub(lambda m: str(resolve(m.group(1))), value)
        if isinstance(value, dict):
            return {k: walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return value

    return walk(params)


def spawn(run_id: str) -> None:
    """Run the task in a background thread unless it is already running."""
    with _lock:
        if run_id in _active_threads:
            return
        _active_threads.add(run_id)
    thread = threading.Thread(target=_thread_entry, args=(run_id,), daemon=True, name=f"exec-{run_id}")
    thread.start()


def _thread_entry(run_id: str) -> None:
    try:
        run_task(run_id)
    except WorkerCrashSimulated as exc:
        log.warning("simulated crash: %s", exc)
    except Exception as exc:  # noqa: BLE001
        import traceback

        tb = traceback.format_exc()
        log.exception("executor crashed for run %s", run_id)
        # 崩溃入库：任务详情/事件流可见，不再依赖 stderr（静默死亡的教训）
        try:
            with SessionLocal() as s2:
                task = s2.get(Task, run_id)
                if task is not None:
                    events_mod.append_event(
                        s2, task.tenant_id, run_id, "trace",
                        payload={"executor_crash": tb[-1500:], "crash_at": task.current_step_id},
                    )
        except Exception:  # noqa: BLE001
            pass
    finally:
        with _lock:
            _active_threads.discard(run_id)


def run_task(run_id: str) -> None:
    global MOCK_CRASH_AT_STEP
    session = SessionLocal()
    # finally 会引用心跳句柄：必须在 try 之前初始化，否则早期 return 走 finally 时 UnboundLocalError
    heartbeat_stop = threading.Event()
    token_box = {"v": 0}
    try:
        task = session.get(Task, run_id)
        if task is None:
            return
        if task.status == "PENDING":
            if not cas_transition(session, task, "RUNNING"):
                return  # lost the race
            events_mod.append_event(session, task.tenant_id, run_id, "task_status_changed",
                                    payload={"from": "PENDING", "to": "RUNNING"})
            task.started_at = utcnow()
            session.commit()

        scenario = load_template(session, task.scenario_id, task.scenario_version)
        events_mod.append_event(session, task.tenant_id, run_id, "plan_generated",
                                payload={"scenario_id": task.scenario_id,
                                         "step_ids": [s["step_id"] for s in scenario["steps"]]})

        steps = topological_order(scenario)
        done_states = {"SUCCEEDED", "FAILED"}
        existing = {
            ts.step_id: ts
            for ts in session.query(TaskStep).filter(TaskStep.run_id == run_id).all()
        }
        degraded = any(ts.status == "FAILED" for ts in existing.values())
        outputs = {ts.step_id: (ts.output or {}) for ts in existing.values() if ts.status == "SUCCEEDED"}

        # Phase 2: 租约获取（FR-06）——拿不到说明别的 Worker 在跑
        worker_id = WORKER_ID or new_worker_id()
        lease = acquire_lease(session, run_id, task.tenant_id, worker_id,
                              ttl_s=int(config.LEASE_TTL_S))
        if lease is None:
            return  # 另一个存活 Worker 持有租约
        fencing_token = lease["fencing_token"]
        token_box["v"] = fencing_token
        # heartbeat_stop 已在 try 前初始化（finally 引用它）

        def _heartbeat() -> None:
            """FR-06 心跳续期（PRD 7: 心跳 10s）：LLM 长调用期间保住租约。"""
            interval = min(10.0, max(1.0, int(config.LEASE_TTL_S) / 3))
            while not heartbeat_stop.wait(interval):
                try:
                    with SessionLocal() as hs:
                        renewed = acquire_lease(hs, run_id, task.tenant_id, worker_id,
                                                ttl_s=int(config.LEASE_TTL_S))
                        if renewed:
                            token_box["v"] = renewed["fencing_token"]
                except Exception:  # noqa: BLE001
                    log.warning("heartbeat failed for %s", run_id, exc_info=True)

        hb_thread = threading.Thread(target=_heartbeat, daemon=True, name=f"hb-{run_id}")
        hb_thread.start()

        for step in steps:
            if step["step_id"] in existing:
                continue
            session.expire_all()
            task = session.get(Task, run_id)
            if task is None or task.status != "RUNNING":
                return  # paused / cancelled / waiting approval: stop at boundary
            fencing_token = token_box["v"]
            if not verify_lease(session, run_id, worker_id, fencing_token):
                events_mod.append_event(session, task.tenant_id, run_id, "trace",
                                        payload={"lease_lost": True, "step": step["step_id"]})
                return  # 租约丢失（LEASE_LOST）：自杀，等新 Worker 接管

            # FR-10 loop budget: tokens / wall time hard stop
            budget_error = _check_budget(session, task)
            if budget_error:
                heartbeat_stop.set()
                _fail_task(session, run_id, budget_error)
                return

            # MOCK_CRASH_AT_STEP：在指定步骤开头模拟 Worker 崩溃（进程级退出由测试控制）
            if MOCK_CRASH_AT_STEP and step["step_id"] == MOCK_CRASH_AT_STEP:
                MOCK_CRASH_AT_STEP = None  # 只触发一次
                raise WorkerCrashSimulated(run_id, step["step_id"])

            outcome = _execute_step(session, task, step, outputs, fencing_token=token_box["v"])
            if outcome["status"] == "WAITING_APPROVAL":
                heartbeat_stop.set()
                return  # s6b stopped the run
            if outcome["status"] == "FAILED":
                if not outcome.get("degraded") and \
                        outcome["error_code"] not in DEGRADABLE_ERROR_CODES:
                    heartbeat_stop.set()
                    _fail_task(session, run_id, outcome["error_code"])
                    return
                degraded = True

        heartbeat_stop.set()
        session.expire_all()
        task = session.get(Task, run_id)
        if task is not None and task.status == "RUNNING":
            final_status = "PARTIAL_SUCCEEDED" if degraded else "SUCCEEDED"
            if cas_transition(session, task, final_status):
                task.finished_at = utcnow()
                session.commit()
                release_lease(session, run_id, worker_id)
                events_mod.append_event(session, task.tenant_id, run_id, "task_status_changed",
                                        payload={"from": "RUNNING", "to": final_status})
    finally:
        heartbeat_stop.set()  # 崩溃/异常退出也停心跳，否则僵尸心跳永久续租，接管者拿不到租约
        session.close()


def _fail_task(session: Session, run_id: str, error_code: str) -> None:
    session.expire_all()
    task = session.get(Task, run_id)
    if task is None or task.status != "RUNNING":
        return
    # 先写 error_code 再 CAS 终态：观察到 FAILED 时 error_code 必然已提交
    task.error_code = error_code
    session.commit()
    if cas_transition(session, task, "FAILED"):
        events_mod.append_event(session, task.tenant_id, run_id, "task_status_changed",
                                payload={"from": "RUNNING", "to": "FAILED", "error_code": error_code})


def _upsert_step(session: Session, task: Task, step: dict, **fields) -> TaskStep:
    row = session.query(TaskStep).filter(TaskStep.run_id == task.id, TaskStep.step_id == step["step_id"]).first()
    if row is None:
        row = TaskStep(
            run_id=task.id, tenant_id=task.tenant_id, step_id=step["step_id"],
            name=step.get("name", ""), type=step.get("type", ""),
            tool=step.get("tool"), status="PENDING",
        )
        session.add(row)
    for key, value in fields.items():
        setattr(row, key, value)
    session.commit()
    return row


def _execute_step(session: Session, task: Task, step: dict, outputs: dict,
                  fencing_token: int = 0) -> dict:
    step_id = step["step_id"]
    # 可配置步间延迟：模拟长任务（PRD 16 风险表"30 分钟任务 Demo 难演示"），测试 pause/resume
    delay = config.STEP_DELAY_S
    if delay:
        time.sleep(delay)
    context = {"input": task.input or {}, "steps": {sid: {"output": out} for sid, out in outputs.items()}}
    row = _upsert_step(session, task, step, status="RUNNING", started_at=utcnow())
    # FR-05: Step 边界必写 checkpoint（fencing token CAS 保护）
    ck = write_checkpoint(session, task.id, step_id, task.tenant_id, fencing_token,
                          {"entered": True, "type": step.get("type")})
    if not ck["ok"]:
        # 旧 Worker 延迟回写被拒：自杀（PRD 13.2 / 8.3-2）
        raise WorkerCrashSimulated(task.id, step_id)
    events_mod.append_event(session, task.tenant_id, task.id, "checkpoint_saved", step_id=step_id,
                            payload={"version": ck["version"], "fencing_token": ck["fencing_token"]})
    events_mod.append_event(session, task.tenant_id, task.id, "step_started", step_id=step_id,
                            payload={"name": step.get("name"), "type": step.get("type")})
    session.expire_all()
    task = session.get(Task, task.id)

    try:
        params = interpolate(step.get("params") or {}, context)
    except UnresolvedVariable as exc:
        return _step_failed(session, task, step, row, exc.code,
                            f"unresolved variable {exc.path} (fail-closed)")

    try:
        result = _dispatch_step(session, task, step, params, context, fencing_token)
    except ToolError as exc:
        return _step_failed(session, task, step, row, exc.code, exc.message)
    except UnresolvedVariable as exc:
        return _step_failed(session, task, step, row, exc.code, str(exc))

    # success bookkeeping
    row.status = "SUCCEEDED"
    row.output = result
    row.args_digest = result.get("args_digest")
    row.draft_digest = result.get("draft_digest")
    row.call_index = 0
    row.finished_at = utcnow()
    session.commit()
    outputs[step_id] = result
    session.expire_all()
    task = session.get(Task, task.id)
    task.current_step_id = step_id
    session.commit()
    events_mod.append_event(session, task.tenant_id, task.id, "step_completed", step_id=step_id,
                            payload={"type": step.get("type")})
    return {"status": "SUCCEEDED"}


def _step_failed(session: Session, task: Task, step: dict, row: TaskStep, error_code: str, message: str) -> dict:
    row.status = "FAILED"
    row.error_code = error_code
    row.finished_at = utcnow()
    session.commit()
    events_mod.append_event(session, task.tenant_id, task.id, "step_failed", step_id=step["step_id"],
                            payload={"error_code": error_code, "message": message})
    # degradable 步骤（对话生成的计划）：内容/上游质量失败降级为 PARTIAL，不拖垮整链
    if error_code in DEGRADABLE_ERROR_CODES or step.get("degradable"):
        return {"status": "FAILED", "error_code": error_code, "degraded": True}
    return {"status": "FAILED", "error_code": error_code}


# ------------------------------------------------------------- step dispatch

def _dispatch_step(session: Session, task: Task, step: dict, params: dict, context: dict,
                   fencing_token: int = 0) -> dict:
    stype = step.get("type")
    ctx = {
        "run_id": task.id, "step_id": step["step_id"], "actor_id": task.user_id,
        "user_id": task.user_id, "trace_id": task.id,
        "owner_token": fencing_token, "call_index": 0,
    }

    if stype == "tool_call" or (stype == "validate" and step.get("tool")):
        call = gateway.call_tool(
            session, tenant_id=task.tenant_id, role=_role_of(session, task),
            tool_name=step["tool"], tool_args=params, ctx=ctx,
            max_retries=int(step.get("max_retries", 0)),
        )
        result = call["result"]
        events_mod.append_event(session, task.tenant_id, task.id, "tool_call", step_id=step["step_id"],
                                payload={"tool": step["tool"], "args_digest": call["args_digest"]})
        events_mod.append_event(session, task.tenant_id, task.id, "tool_result", step_id=step["step_id"],
                                payload={"tool": step["tool"], "result": result})
        if step.get("type") == "validate":
            return _finalize_report(session, task, params, result, call["args_digest"])
        return {"args_digest": call["args_digest"], **result}

    if stype == "llm_generate":
        raw, llm_meta, mock_base = _generate_llm_output(session, task, step, params)
        usage = llm_meta.get("usage")
        if usage:
            _accumulate_tokens(session, task, usage)
        # 结构化输出契约 + 三级解析降级 (FR-12)：raw_parse -> json_repair -> fallback
        try:
            result = _parse_structured_or_fail(step, raw)
        except ToolError as exc:
            # 对话生成的计划标记 degradable：LLM 输出不合规时降级 mock 兜底（FR-13），
            # 不让整条链路因内容质量失败；内置场景保持严格（转人工/失败）
            if exc.code == "LOW_CONFIDENCE_PARSE" and step.get("degradable"):
                events_mod.append_event(session, task.tenant_id, task.id, "model_fallback",
                                        step_id=step["step_id"],
                                        payload={"reason": str(exc.message)[:300],
                                                 "fallback": "mock_generator",
                                                 "level": "L3_degrade"})
                result = {**mock_base, "parse_level": "fallback", "model_fallback": True}
            else:
                raise
        if llm_meta.get("provider") == "real" and isinstance(result, dict):
            # mock 副作用保底（如 report 落库），LLM 内容覆盖同名字段；
            # 但摘要字段不可信（LLM 会编造非 sha256 的值），一律以 mock_base 为准
            result = {**mock_base, **result, "parse_level": result.get("parse_level", "raw_parse")}
            for _digest_key in ("args_digest", "draft_digest"):
                if _digest_key in mock_base and isinstance(result.get(_digest_key), str) \
                        and len(result[_digest_key]) != 64:
                    result[_digest_key] = mock_base[_digest_key]
            # PRD 8.3-10: executed 只表示 external_write 是否执行，LLM 生成草稿不得置 true
            if "executed" in result:
                result["executed"] = False
        return result

    if stype == "memory_read":
        return _memory_read(session, task, step, params)

    if stype == "approval_gate":
        return _approval_gate(session, task, step, params)

    if stype == "memory_write":
        # 系统内部写由系统 Worker 身份执行（PRD 2: system 角色），审计记录仍挂原发起人
        return _system_write(session, task, step, params, {**ctx, "role": "system"})

    raise ToolError("TOOL_FAILED", f"step type {stype} not supported")


def _parse_structured_or_fail(step: dict, raw: Any) -> dict:
    schema = step.get("output_schema")
    try:
        parsed = parse_structured(raw, schema)
    except LowConfidenceParse as exc:
        raise ToolError("LOW_CONFIDENCE_PARSE", str(exc)) from None
    result = parsed["value"]
    if isinstance(result, dict):
        result = {**result, "parse_level": parsed["level"]}
    return result


def _memory_read(session: Session, task: Task, step: dict, params: dict) -> dict:
    """memory_read: 检索长期记忆（Phase 4 统一走 memory service）。

    强制 tenant 过滤 (FR-30)；查不到返回空结果而非报错（首跑无历史是常态）。
    """
    from runtime.memory.service import search_memories

    rows = search_memories(
        session, tenant_id=task.tenant_id,
        entity=str(params.get("entity", "")) or None,
        attribute=params.get("attribute"),
        top_k=int(params.get("top_k", 5)),
    )
    return {
        "memories": [
            {"entity": m.entity, "attribute": m.attribute, "content": m.content,
             "importance": m.importance, "version": m.version}
            for m in rows
        ],
        "total": len(rows),
    }


def _role_of(session: Session, task: Task) -> str:
    from runtime.models import User

    user = session.get(User, task.user_id)
    return user.role if user else "system"


# ---- s6a/s5: deterministic mock LLM generation (PRD 5.5, Phase 0 不接 LLM)

def _mock_llm_generate(session: Session, task: Task, step: dict, params: dict) -> dict:
    """确定性 mock 生成器（Phase 1a 不接 LLM，Phase 1b 换真实 LLM）。

    按 step.generator 字段分发给注册的 mock 生成器；框架不认业务语义。
    """
    generator = step.get("generator", "generic")
    if generator == "suggest_draft":
        return _mock_suggest_draft(task, params)
    if generator == "report_draft":
        return _mock_report_draft(session, task, params)
    if generator == "data_summary":
        return {
            "data_summary": f"客户 {params.get('customer_id')} 总市值 {params.get('total_market_value')}，风险等级 {params.get('risk_level')}",
            "metrics": {"total_market_value": params.get("total_market_value"),
                        "risk_level": params.get("risk_level")},
        }
    if generator == "clause_summary":
        return {"summary": f"{params.get('industry')} 相关条款摘要（mock）：核心义务、违约责任、终止条件已核对。",
                "clause_count": 6}
    if generator == "risk_points":
        return {"risk_points": [
            {"point": "违约金比例上限未约定", "severity": "medium", "ratio": 0.1},
            {"point": "争议解决条款缺失", "severity": "low", "ratio": 0.05},
        ]}
    if generator == "triage":
        return {"ticket_type": "account_service", "priority": "medium",
                "assigned_queue": "general",
                "based_on_history": params.get("history")}
    # generic 兜底：透传输入作为最小结构化输出（params 平铺到顶层，
    # 使 {{steps.<id>.output.<param>}} 可解析；echo 保留原始嵌套便于调试）
    return {"result": "ok", "echo": params, **(params or {})}


def _mock_suggest_draft(task: Task, params: dict) -> dict:
    """s6a: 生成调仓建议草稿 — executed=false, draft_digest 可复算."""
    templates = gateway._load_mock("trade_suggest.json")
    risk_level = params.get("risk_level")
    template = next((t for t in templates if t["risk_level"] == risk_level), templates[0])
    suggestions = template["suggestions"]
    draft_digest = args_digest(suggestions)  # sha256(canonical_json(normalize_args(draft)))
    return {
        "suggestions": suggestions,
        "executed": False,  # 建议草稿不得置 true（PRD 8.3-10）
        "draft_ref": f"mock:trade_suggest/{template['suggest_id']}",
        "draft_digest": draft_digest,
        "disclaimer": template["disclaimer"],
    }


def _mock_report_draft(session: Session, task: Task, params: dict) -> dict:
    """s5: 只出草稿（FR-49）—— report row status=draft."""
    content = {
        "title": f"客户 {params.get('customer_id')} 投资复盘报告",
        "customer_id": params.get("customer_id"),
        "risk_level": params.get("risk_level"),
        "total_market_value": params.get("total_market_value"),
        "report_count": params.get("report_count"),
        "status": "draft",
    }
    report = Report(
        tenant_id=task.tenant_id, run_id=task.id, report_version=1, status="draft",
        content=content, content_hash=args_digest(content),
        model_version=task.model_version, harness_version=task.harness_version,
        executed=False,
    )
    session.add(report)
    session.commit()
    return {"report_draft": content, "report_id": report.id, "args_digest": args_digest(content)}


# ---- s7: 合规校验 + 报告 finalize（FR-49）

def _finalize_report(session: Session, task: Task, params: dict, compliance_result: dict, args_digest_value: str) -> dict:
    report = (
        session.query(Report)
        .filter(Report.run_id == task.id)
        .order_by(Report.report_version.desc())
        .first()
    )

    if not compliance_result.get("passed"):
        if report is not None:
            report.status = "invalid"
            session.commit()
        raise ToolError("COMPLIANCE_FAILED",
                        "compliance violations: " + json.dumps(compliance_result.get("violations", []), ensure_ascii=False))

    # 无 report 草稿的模板（如 contract_review）：validate 只做校验，不 finalize
    if report is None:
        return {"passed": True, "violations": [], "report_finalized": False,
                "args_digest": args_digest_value}

    # 无业务审批模板：status=final、executed=false、审批字段为 null 合法（PRD 10.3）
    report.status = "final"
    report.executed = False
    report.draft_approval_id = None
    report.execution_approval_id = None
    report.approved_by = None
    report.args_digest = None  # executed=false -> args_digest 可为 null
    content = dict(report.content or {})
    content["compliance"] = {"passed": True}
    content["finalized_at_step"] = "s7"
    # 有草稿审批的模板：回填 draft 审批引用（PRD 10.3 分支校验）
    from runtime.approval.models import Approval as ApprovalModel

    draft_approval = (
        session.query(ApprovalModel)
        .filter(ApprovalModel.run_id == task.id, ApprovalModel.status == "approved")
        .order_by(ApprovalModel.created_at.desc())
        .first()
    )
    if draft_approval is not None:
        report.draft_approval_id = draft_approval.id
        report.approved_by = draft_approval.approver_id
        content["draft_approval_id"] = draft_approval.id
    report.content = content
    report.content_hash = args_digest(content)
    # PRD 10.3 分支校验：executed=true 必须有已消费 execution 审批
    if report.executed:
        if not report.execution_approval_id:
            report.status = "invalid"
            session.commit()
            raise ToolError("REPORT_INVALID", "executed=true without consumed execution approval")
    session.commit()
    events_mod.append_event(session, task.tenant_id, task.id, "report_finalized",
                            payload={"report_id": report.id, "status": "final", "executed": False})
    return {"passed": True, "violations": [], "report_finalized": True, "args_digest": args_digest_value}


# ---- s6b: approval gate（PRD 5.5）

def _approval_gate(session: Session, task: Task, step: dict, params: dict) -> dict:
    def _find_draft_source() -> TaskStep | None:
        """草稿来源：优先 s6a（内置模板），否则取 gate 上游/任意含 suggestions 的步骤。"""
        row_s6a = (
            session.query(TaskStep)
            .filter(TaskStep.run_id == task.id, TaskStep.step_id == "s6a")
            .first()
        )
        if row_s6a and row_s6a.output:
            return row_s6a
        deps = step.get("depends_on") or []
        candidates: list[TaskStep] = []
        if deps:
            candidates = (
                session.query(TaskStep)
                .filter(TaskStep.run_id == task.id, TaskStep.step_id.in_(deps),
                        TaskStep.status == "SUCCEEDED")
                .all()
            )
        if not candidates:
            candidates = (
                session.query(TaskStep)
                .filter(TaskStep.run_id == task.id, TaskStep.status == "SUCCEEDED")
                .all()
            )
        for cand in sorted(candidates, key=lambda c: c.id):
            out = cand.output or {}
            if out.get("suggestions") or out.get("draft_digest"):
                return cand
        # 上游没有草稿时扩大到全部成功步骤（按执行顺序，取最近一个含草稿的；
        # 排除审批 gate 自身——gate 输出里的 draft_digest 是审批引用不是新草稿）
        all_done = (
            session.query(TaskStep)
            .filter(TaskStep.run_id == task.id, TaskStep.status == "SUCCEEDED")
            .order_by(TaskStep.id)
            .all()
        )
        found: TaskStep | None = None
        for cand in all_done:
            if cand.type == "approval_gate":
                continue
            out = cand.output or {}
            if out.get("suggestions") or out.get("draft_digest"):
                found = cand  # 不 break：取最近（后执行的）草稿
        return found

    draft_row = _find_draft_source()
    s6a_output = (draft_row.output if draft_row else None) or {}
    if not s6a_output:
        raise ToolError("TOOL_FAILED", "approval gate has no upstream draft (suggestions/draft_digest)")

    draft_digest = params.get("draft_digest") or s6a_output.get("draft_digest")
    draft_ref = params.get("draft_ref") or s6a_output.get("draft_ref")
    frozen_args = {"draft_ref": draft_ref, "draft_digest": draft_digest, "suggestions": s6a_output.get("suggestions")}
    args_digest_value = args_digest(frozen_args)

    approval = Approval(
        id=uuid.uuid4().hex[:16],
        tenant_id=task.tenant_id,
        run_id=task.id,
        step_id=step["step_id"],
        approval_type="draft",
        tool_name=None,
        frozen_args=frozen_args,
        args_digest=args_digest_value,
        draft_digest=draft_digest,
        draft_ref=draft_ref,
        requester_id=task.user_id,
        required_approver_role=step.get("approval_role", "risk_approver"),
        status="pending",
        approval_policy=step.get("approval_policy", "FAIL_ON_REJECT"),
    )
    session.add(approval)

    row = session.query(TaskStep).filter(TaskStep.run_id == task.id, TaskStep.step_id == step["step_id"]).first()
    if row is not None:
        row.status = "SUCCEEDED"
        row.output = {"approval_id": approval.id, "draft_digest": draft_digest,
                      "approval_required": True, "args_digest": args_digest_value}
        row.frozen_args = frozen_args
        row.args_digest = args_digest_value
        row.draft_digest = draft_digest
        row.finished_at = utcnow()
    task.current_step_id = step["step_id"]
    session.commit()

    events_mod.append_event(session, task.tenant_id, task.id, "approval_required",
                            step_id=step["step_id"],
                            payload={"approval_id": approval.id, "approval_type": "draft",
                                     "required_role": approval.required_approver_role,
                                     "draft_digest": draft_digest})
    if cas_transition(session, task, "WAITING_APPROVAL"):
        events_mod.append_event(session, task.tenant_id, task.id, "task_status_changed",
                                payload={"from": "RUNNING", "to": "WAITING_APPROVAL",
                                         "approval_id": approval.id})
    return {"approval_id": approval.id, "approval_required": True}


# ---- s8: 系统写（audit + memory；Phase 4 扩展冲突消解）

def _system_write(session: Session, task: Task, step: dict, params: dict, ctx: dict) -> dict:
    role = ctx.get("role", "system")
    audit_call = gateway.call_tool(
        session, tenant_id=task.tenant_id, role=role,
        tool_name="audit.write", tool_args=params, ctx=ctx,
    )
    memory_call = gateway.call_tool(
        session, tenant_id=task.tenant_id, role=role,
        tool_name="memory.write",
        tool_args={
            "entity": params.get("resource", task.id),
            "attribute": "last_review",
            "content": f"review finalized via run {task.id}",
            "importance": 0.6,
        },
        ctx=ctx,
    )
    return {
        "args_digest": audit_call["args_digest"],
        "audit": audit_call["result"],
        "memory": memory_call["result"],
    }


# ---- FR-10 loop budget -----------------------------------------------------

def _load_harness(session: Session, harness_version: str) -> dict | None:
    from runtime.models import HarnessConfig

    row = (
        session.query(HarnessConfig)
        .filter(HarnessConfig.name == harness_version)
        .order_by(HarnessConfig.version.desc())
        .first()
    )
    return row.config if row else None


def _check_budget(session: Session, task: Task) -> str | None:
    """FR-10: max_tokens / max_wall_time 硬预算。超限返回 BUDGET_EXCEEDED。"""
    harness = _load_harness(session, task.harness_version)
    if not harness:
        return None
    loop = (harness.get("layers") or {}).get("loop_budget") or {}
    used = (task.tokens_in or 0) + (task.tokens_out or 0)
    max_tokens = loop.get("max_tokens")
    if max_tokens and used > int(max_tokens):
        return "BUDGET_EXCEEDED"
    max_wall = loop.get("max_wall_time_s")
    if max_wall and task.started_at is not None:
        started = task.started_at
        if started.tzinfo is None:
            # SQLite 不保留 tz 信息，读回 naive datetime；按 UTC 归一化
            started = started.replace(tzinfo=timezone.utc)
        elapsed = (utcnow() - started).total_seconds()
        if elapsed > float(max_wall):
            return "BUDGET_EXCEEDED"
    return None


def _accumulate_tokens(session: Session, task: Task, usage: dict) -> None:
    session.expire_all()
    fresh = session.get(Task, task.id)
    fresh.tokens_in = (fresh.tokens_in or 0) + int(usage.get("input_tokens", 0))
    fresh.tokens_out = (fresh.tokens_out or 0) + int(usage.get("output_tokens", 0))
    session.commit()


# ---- Phase 1b: real LLM generation with mock fallback (FR-13) --------------

_LLM_SYSTEM_PROMPT = (
    "你是企业 Agent 运行时中的步骤生成器。根据给定参数生成业务输出。"
    "严格只输出一个符合给定 JSON Schema 的 JSON 对象：不要解释、不要 markdown 代码栅栏、不要多余文本。"
)


def _generate_llm_output(session: Session, task: Task, step: dict, params: dict) -> tuple[Any, dict, dict]:
    """provider=real 调 LLM；失败降级 mock 生成器并写 model_fallback 事件（FR-13）。

    mock 生成器总是先执行（保留 report 落库等副作用），返回 (raw, meta, mock_base)。
    """
    mock_base = _mock_llm_generate(session, task, step, params)
    if config.LLM_PROVIDER != "real":
        return mock_base, {"provider": "mock"}, mock_base

    user_prompt = json.dumps({
        "step_name": step.get("name"),
        "generator": step.get("generator"),
        "params": params,
        "output_schema": step.get("output_schema") or {},
        "instruction": "根据 params 生成合理的业务输出，字段必须满足 output_schema。",
    }, ensure_ascii=False)
    resp = None
    for attempt in (1, 2):  # degradable 步骤：网关抖动/超时重试一次
        try:
            resp = call_llm(_LLM_SYSTEM_PROMPT, user_prompt)
            break
        except LLMError as exc:
            if attempt == 2 or not step.get("degradable"):
                events_mod.append_event(session, task.tenant_id, task.id, "model_fallback",
                                        step_id=step["step_id"],
                                        payload={"reason": str(exc)[:300],
                                                 "fallback": "mock_generator",
                                                 "attempts": attempt})
                mock_base["model_fallback"] = True
                return mock_base, {"provider": "mock"}, mock_base
            log.warning("llm attempt %d failed for %s/%s: %s", attempt, task.id,
                        step["step_id"], exc)

    # 带反馈重试：输出不满足 schema 时，把校验错误喂回去让它重新生成一次
    # （仅 degradable 步骤——对话生成的计划；内置场景保持一次生成 + 人工/失败语义）
    if step.get("degradable"):
        try:
            parse_structured(resp["text"], step.get("output_schema") or {})
        except LowConfidenceParse as exc:
            feedback_prompt = (
                user_prompt + "\n\n你上一次的输出未满足 schema，错误：" + str(exc) +
                "。请重新生成，只输出一个符合 output_schema 的 JSON 对象（包含全部 required 字段）。")
            try:
                resp2 = call_llm(_LLM_SYSTEM_PROMPT, feedback_prompt)
                parse_structured(resp2["text"], step.get("output_schema") or {})
                events_mod.append_event(session, task.tenant_id, task.id, "model_fallback",
                                        step_id=step["step_id"],
                                        payload={"reason": "schema feedback retry",
                                                 "fallback": "llm_retry", "level": "L2.5"})
                resp = resp2
            except (LLMError, LowConfidenceParse):
                pass  # 重试仍失败 -> 走原有 L3 降级路径

    usage = resp.get("usage", {})
    events_mod.append_event(session, task.tenant_id, task.id, "trace",
                            step_id=step["step_id"],
                            payload={"llm_model": resp.get("model"), "usage": usage,
                                     "prompt_chars": len(user_prompt)})
    return resp["text"], {"provider": "real", "model": resp.get("model"), "usage": usage}, mock_base
