"""FR-10 loop budget: token / wall-time 硬预算."""
from datetime import timedelta

from runtime.models import Task, utcnow
from runtime.orchestrator.executor import _check_budget


def _task(**kw):
    defaults = dict(id="r_test", tenant_id="t1", user_id="u", scenario_id="s",
                    scenario_version="1", status="RUNNING", harness_version="harness_v1",
                    tokens_in=0, tokens_out=0, started_at=utcnow())
    defaults.update(kw)
    return Task(**defaults)


def _harness(max_tokens=None, max_wall=None):
    return {"layers": {"loop_budget": {
        **({"max_tokens": max_tokens} if max_tokens is not None else {}),
        **({"max_wall_time_s": max_wall} if max_wall is not None else {}),
    }}}


def test_token_budget_exceeded(monkeypatch):
    import runtime.orchestrator.executor as ex

    monkeypatch.setattr(ex, "_load_harness", lambda session, v: _harness(max_tokens=100))
    task = _task(tokens_in=80, tokens_out=30)  # 110 > 100
    assert _check_budget(None, task) == "BUDGET_EXCEEDED"


def test_token_budget_ok(monkeypatch):
    import runtime.orchestrator.executor as ex

    monkeypatch.setattr(ex, "_load_harness", lambda session, v: _harness(max_tokens=1000))
    task = _task(tokens_in=80, tokens_out=30)
    assert _check_budget(None, task) is None


def test_wall_time_budget_exceeded(monkeypatch):
    import runtime.orchestrator.executor as ex

    monkeypatch.setattr(ex, "_load_harness", lambda session, v: _harness(max_wall=60))
    task = _task(started_at=utcnow() - timedelta(seconds=120))
    assert _check_budget(None, task) == "BUDGET_EXCEEDED"


def test_no_harness_no_budget(monkeypatch):
    import runtime.orchestrator.executor as ex

    monkeypatch.setattr(ex, "_load_harness", lambda session, v: None)
    assert _check_budget(None, _task()) is None
