"""scenario_loader: load scenario templates from DB (seeded from seed/scenarios/).

No step is hardcoded (FR-47). Includes a structural validator (subset of
FR-48 Plan Validator; the full 10-check validator lands in Phase 1b).
"""
from __future__ import annotations

import json
import re
from typing import Any

from sqlalchemy.orm import Session

from runtime.models import ScenarioTemplate

ALLOWED_STEP_TYPES = {
    "tool_call", "llm_generate", "approval_gate", "validate", "memory_read", "memory_write",
}
ALLOWED_WRITE_POLICY_KEYS = {"system_internal", "business_internal", "external_write"}

# 提取 params 中的 {{path}} 引用（静态校验用）
_VAR_PATH_RE = re.compile(r"\{\{\s*([a-zA-Z0-9_.\[\]]+)\s*\}\}")


def _collect_var_paths(value) -> list[str]:
    found: list[str] = []
    if isinstance(value, str):
        found.extend(m.group(1) for m in _VAR_PATH_RE.finditer(value))
    elif isinstance(value, dict):
        for v in value.values():
            found.extend(_collect_var_paths(v))
    elif isinstance(value, list):
        for v in value:
            found.extend(_collect_var_paths(v))
    return found


class ScenarioNotFoundError(KeyError):
    pass


class PlanInvalidError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def load_template_from_file(path) -> dict[str, Any]:
    return json.loads(open(path, encoding="utf-8").read())


def load_template(session: Session, scenario_id: str, scenario_version: str | None = None) -> dict[str, Any]:
    q = session.query(ScenarioTemplate).filter(ScenarioTemplate.id == scenario_id)
    if scenario_version:
        q = q.filter(ScenarioTemplate.version == scenario_version)
    row = q.order_by(ScenarioTemplate.version.desc()).first()
    if row is None:
        raise ScenarioNotFoundError(f"{scenario_id}@{scenario_version or 'latest'}")
    return row.definition


def validate_plan(scenario: dict[str, Any]) -> list[str]:
    """Structural validation; returns list of problems (empty = valid)."""
    problems: list[str] = []
    steps = scenario.get("steps") or []
    if not steps:
        problems.append("steps must be non-empty")
        return problems

    step_ids = [s.get("step_id") for s in steps]
    if any(not sid for sid in step_ids):
        problems.append("every step needs step_id")
        return problems
    if len(step_ids) != len(set(step_ids)):
        problems.append("duplicate step_id")

    id_set = set(step_ids)
    for step in steps:
        sid = step.get("step_id")
        if step.get("type") not in ALLOWED_STEP_TYPES:
            problems.append(f"{sid}: unknown step type {step.get('type')}")
        for dep in step.get("depends_on") or []:
            if dep not in id_set:
                problems.append(f"{sid}: depends_on unknown step {dep}")
        if step.get("tool") and step.get("type") not in ("tool_call", "validate", "memory_write"):
            problems.append(f"{sid}: type {step['type']} must not declare tool")

    # DAG acyclic (topological check)
    remaining = {sid: set(step.get("depends_on") or []) for step, sid in zip(steps, step_ids)}
    resolved: set[str] = set()
    while remaining:
        ready = {sid for sid, deps in remaining.items() if deps <= resolved}
        if not ready:
            problems.append(f"dependency cycle among: {sorted(remaining)}")
            break
        resolved |= ready
        for sid in ready:
            remaining.pop(sid)

    mandatory = scenario.get("mandatory_steps") or []
    missing_mandatory = set(mandatory) - id_set
    if missing_mandatory:
        problems.append(f"mandatory_steps reference unknown steps: {sorted(missing_mandatory)}")

    gates = scenario.get("required_gates") or []
    for gate in gates:
        step_part = gate.split(":")[0]
        if step_part not in id_set:
            problems.append(f"required_gates reference unknown step: {gate}")
        step = next((s for s in steps if s.get("step_id") == step_part), None)
        if step is not None and step.get("type") == "approval_gate":
            # 审批 gate 不可删（FR-48）
            pass
    # approval gate steps must appear in required_gates
    gate_step_ids = {g.split(":")[0] for g in gates}
    for step in steps:
        if step.get("type") == "approval_gate" and step["step_id"] not in gate_step_ids:
            problems.append(f"approval gate {step['step_id']} missing from required_gates")
        if step.get("type") == "approval_gate" and not step.get("approval_role"):
            problems.append(f"approval gate {step['step_id']} missing approval_role")

    # 审批 gate 不可删（FR-48）：模板声明了草稿审批，就必须存在 approval_gate 步骤
    if scenario.get("has_draft_approval") and not any(
        s.get("type") == "approval_gate" for s in steps
    ):
        problems.append("has_draft_approval=true but no approval_gate step (gate must not be deleted)")

    # 变量引用静态校验（FR-48 第 10 项）
    declared_steps = set(step_ids)
    input_props = ((scenario.get("input_schema") or {}).get("properties")) or {}
    for step in steps:
        for raw_path in _collect_var_paths(step.get("params")):
            if raw_path.startswith("steps."):
                target = raw_path.split(".")[1]
                if target not in declared_steps:
                    problems.append(f"{step.get('step_id')}: variable references unknown step '{target}'")
            elif raw_path.startswith("input."):
                key = raw_path.split(".")[1]
                if input_props and key not in input_props:
                    problems.append(f"{step.get('step_id')}: variable references unknown input key '{key}'")
            elif raw_path.startswith("memory."):
                pass  # Phase 4 生效，加载期放行

    allowed_tools = set(scenario.get("allowed_tools") or [])
    for step in steps:
        tool = step.get("tool")
        if tool and allowed_tools and tool not in allowed_tools:
            problems.append(f"{step.get('step_id')}: tool {tool} not in allowed_tools")

    write_policy = scenario.get("write_policy") or {}
    for key in write_policy:
        if key not in ALLOWED_WRITE_POLICY_KEYS:
            problems.append(f"write_policy unknown key {key}")

    guards = scenario.get("guards") or {}
    if guards.get("max_steps") is not None and len(steps) > guards["max_steps"]:
        problems.append("steps exceed guards.max_steps")

    return problems


def load_and_validate(session: Session, scenario_id: str, scenario_version: str | None = None) -> dict[str, Any]:
    scenario = load_template(session, scenario_id, scenario_version)
    problems = validate_plan(scenario)
    if problems:
        raise PlanInvalidError("; ".join(problems))
    return scenario


def topological_order(scenario: dict[str, Any]) -> list[dict[str, Any]]:
    """Steps in dependency order (stable for linear templates)."""
    steps = list(scenario["steps"])
    deps = {s["step_id"]: set(s.get("depends_on") or []) for s in steps}
    by_id = {s["step_id"]: s for s in steps}
    ordered: list[dict[str, Any]] = []
    emitted: set[str] = set()
    pending = [s for s in steps]
    while pending:
        progressed = False
        still: list[dict[str, Any]] = []
        for step in pending:
            if deps[step["step_id"]] <= emitted:
                ordered.append(step)
                emitted.add(step["step_id"])
                progressed = True
            else:
                still.append(step)
        if not progressed:
            raise PlanInvalidError("dependency cycle")
        pending = still
    _ = by_id
    return ordered
