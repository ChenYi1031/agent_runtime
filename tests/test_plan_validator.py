"""Plan Validator 10 项单测 (FR-48, Phase 1b DoD).

用例规格放 plan_validator_cases.json（易校验、易扩展），本文件是固定 runner：
每条 case 在 base_plan 上应用 mut，断言 validate_plan 报出 expect 关键字。
"""
import copy
import json
import re
from pathlib import Path

import pytest

from runtime.scenarios.loader import validate_plan

SPEC = json.loads(
    (Path(__file__).resolve().parent / "plan_validator_cases.json").read_text(encoding="utf-8")
)


def _apply(doc: dict, mut: dict) -> dict:
    doc = copy.deepcopy(doc)
    for path, value in mut.items():
        parts = path.split(".")
        target = doc
        for part in parts[:-1]:
            m = re.match(r"^(\w+)\[(\d+)\]$", part)
            if m:
                target = target[m.group(1)][int(m.group(2))]
            else:
                target = target[part]
        last = parts[-1]
        m = re.match(r"^(\w+)\[(\d+)\]$", last)
        if m:
            target[m.group(1)][int(m.group(2))] = value
        else:
            target[last] = value
    return doc


def _append_gate(case: dict, plan: dict) -> None:
    gate = {"step_id": "s3", "type": "approval_gate", "approval_role": "risk_approver",
            "depends_on": ["s2"]}
    if case["id"] == "06c-gate-no-role":
        gate.pop("approval_role")
    plan["steps"].append(gate)
    plan["mandatory_steps"] = ["s1", "s2", "s3"]


@pytest.mark.parametrize("case", SPEC["cases"], ids=[c["id"] for c in SPEC["cases"]])
def test_validator_case(case: dict):
    plan = copy.deepcopy(SPEC["base_plan"])
    if case.get("op") == "append_gate_ok":
        _append_gate(case, plan)
    elif case.get("op") == "append_gate_no_role":
        _append_gate(case, plan)
    elif case.get("mut"):
        plan = _apply(plan, case["mut"])
    problems = validate_plan(plan)
    assert any(case["expect"] in p for p in problems), f"{case['id']}: {problems}"


def test_valid_base_plan_passes():
    assert validate_plan(copy.deepcopy(SPEC["base_plan"])) == []
