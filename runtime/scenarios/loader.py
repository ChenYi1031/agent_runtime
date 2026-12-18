"""scenario_loader: load scenario templates from DB (seeded from seed/scenarios/).

No step is hardcoded (FR-47). Includes a structural validator (subset of
FR-48 Plan Validator; the full 10-check validator lands in Phase 1b).
"""
from __future__ import annotations

import json
from typing import Any

from sqlalchemy.orm import Session

from runtime.models import ScenarioTemplate

ALLOWED_STEP_TYPES = {
    "tool_call", "llm_generate", "approval_gate", "validate", "memory_read", "memory_write",
}
ALLOWED_WRITE_POLICY_KEYS = {"system_internal", "business_internal", "external_write"}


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
