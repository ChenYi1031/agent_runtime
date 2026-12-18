"""状态机非法转移 4 条 (PRD 14 Phase 0 pytest 清单 1) + 合法转移冒烟."""
from runtime.orchestrator.state_machine import can_transition


def test_invalid_pending_to_succeeded():
    assert can_transition("PENDING", "SUCCEEDED") is False


def test_invalid_succeeded_to_running():
    assert can_transition("SUCCEEDED", "RUNNING") is False


def test_invalid_cancelled_to_paused():
    assert can_transition("CANCELLED", "PAUSED") is False


def test_invalid_failed_to_waiting_approval():
    assert can_transition("FAILED", "WAITING_APPROVAL") is False


def test_valid_transitions_smoke():
    assert can_transition("PENDING", "RUNNING")
    assert can_transition("RUNNING", "WAITING_APPROVAL")
    assert can_transition("WAITING_APPROVAL", "RUNNING")
    assert can_transition("RUNNING", "PARTIAL_SUCCEEDED")
    assert can_transition("PAUSED", "RUNNING")
    assert can_transition("WAITING_APPROVAL", "CANCELLED")
