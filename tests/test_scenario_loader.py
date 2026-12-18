"""模板加载 1 条 (PRD 14 Phase 0 pytest 清单 5) + Plan 校验扩展."""
import pytest

from runtime.db import SessionLocal
from runtime.scenarios.loader import (PlanInvalidError, load_and_validate, load_template,
                                      topological_order, validate_plan)


def _session():
    return SessionLocal()


def test_seed_template_loads_eight_steps():
    """FR-47: 从 seed 加载，不硬编码 8 步."""
    with _session() as session:
        scenario = load_and_validate(session, "zhang_review_no_business_approval_v1")
        assert len(scenario["steps"]) == 8
        assert [s["step_id"] for s in scenario["steps"]] == ["s1", "s2", "s3", "s4", "s5", "s6a", "s7", "s8"]
        assert "s6b" not in [s["step_id"] for s in scenario["steps"]]


def test_full_template_nine_steps_with_gate():
    with _session() as session:
        scenario = load_and_validate(session, "zhang_review_v1")
        assert len(scenario["steps"]) == 9
        gate = next(s for s in scenario["steps"] if s["type"] == "approval_gate")
        assert gate["step_id"] == "s6b"
        assert "s6b:approval" in scenario["required_gates"]


def test_cycle_rejected():
    bad = {
        "steps": [
            {"step_id": "a", "type": "llm_generate", "depends_on": ["b"]},
            {"step_id": "b", "type": "llm_generate", "depends_on": ["a"]},
        ],
        "mandatory_steps": ["a", "b"],
        "required_gates": [],
    }
    problems = validate_plan(bad)
    assert any("cycle" in p for p in problems)
    with pytest.raises(PlanInvalidError):
        topological_order(bad)


def test_unknown_tool_rejected():
    bad = {
        "steps": [{"step_id": "a", "type": "tool_call", "tool": "nonexistent.tool"}],
        "mandatory_steps": ["a"],
        "required_gates": [],
        "allowed_tools": ["market-data.get_holdings"],
    }
    problems = validate_plan(bad)
    assert any("not in allowed_tools" in p for p in problems)


def test_mandatory_step_unknown_rejected():
    bad = {
        "steps": [{"step_id": "a", "type": "llm_generate"}],
        "mandatory_steps": ["a", "ghost"],
        "required_gates": [],
    }
    problems = validate_plan(bad)
    assert any("mandatory_steps" in p for p in problems)


def test_versioned_load():
    with _session() as session:
        scenario = load_template(session, "zhang_review_v1", "1.0.0")
        assert scenario["version"] == "1.0.0"
        from runtime.scenarios.loader import ScenarioNotFoundError

        with pytest.raises(ScenarioNotFoundError):
            load_template(session, "zhang_review_v1", "9.9.9")
