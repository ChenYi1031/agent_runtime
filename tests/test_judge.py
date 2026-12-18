"""Phase 7 LLM Judge (FR-34) 测试: mock 跳过 / 解析 / 标记不覆盖规则判分。"""
import pytest

from runtime.benchmark.judge import judge_case, run_judge_for_batch
from runtime.benchmark.models import BenchmarkCase, BenchmarkRun
from runtime.db import SessionLocal
from runtime.models import Task, TaskStep


def _mk_case_and_bench():
    case = BenchmarkCase(case_id="t_judge", version="1.0.0", bucket="normal",
                         prompt="复盘", input={}, scenario_id="zhang_review_v1",
                         expected={"terminal_status": "SUCCEEDED"})
    bench = BenchmarkRun(run_id="r-judge-1", batch_id="b-judge", case_id="t_judge",
                         case_version="1.0.0", model_version="m", harness_version="h",
                         status="PASS", bucket="normal",
                         metrics={"final_status": "SUCCEEDED"})
    return case, bench


def _mk_steps(*outputs):
    return [TaskStep(run_id="r-judge-1", tenant_id="t1", step_id=f"s{i+1}", type="tool_call",
                     status="SUCCEEDED", output=o) for i, o in enumerate(outputs)]


def test_judge_skipped_when_mock():
    case, bench = _mk_case_and_bench()
    verdict = judge_case(case, bench, _mk_steps({"a": 1}), "SUCCEEDED")
    # conftest 强制 LLM_PROVIDER=mock
    assert verdict.get("skipped") is True


def test_judge_parses_llm_verdict(monkeypatch):
    from runtime import config

    monkeypatch.setattr(config, "LLM_PROVIDER", "real")
    monkeypatch.setattr("runtime.benchmark.judge.call_llm",
                        lambda system, prompt, max_tokens=None: {
                            "text": '{"verdict": "PASS", "reason": "切题且给出预期字段"}',
                            "usage": {"input_tokens": 10, "output_tokens": 5},
                            "model": "glm-test"})
    case, bench = _mk_case_and_bench()
    verdict = judge_case(case, bench, _mk_steps({"data_summary": "总市值 100w"}), "SUCCEEDED")
    assert verdict == {"verdict": "PASS", "reason": "切题且给出预期字段", "model": "glm-test"}


def test_judge_bad_output_falls_to_fail(monkeypatch):
    from runtime import config

    monkeypatch.setattr(config, "LLM_PROVIDER", "real")
    monkeypatch.setattr("runtime.benchmark.judge.call_llm",
                        lambda system, prompt, max_tokens=None: {
                            "text": "not json at all", "usage": {}, "model": "glm"})
    case, bench = _mk_case_and_bench()
    verdict = judge_case(case, bench, [], "SUCCEEDED")
    assert verdict.get("skipped") is True  # 不可解析 -> 抽检跳过，不影响规则判分


def test_judge_batch_writes_metrics(monkeypatch):
    """批次级 judge：写回 metrics.judge，报告 judge_flagged 统计。"""
    import uuid

    from runtime.benchmark import report as report_mod
    from runtime import config

    monkeypatch.setattr(config, "LLM_PROVIDER", "real")

    def fake_judge(case, bench, steps, final_status):
        # 规则 PASS 但质量 FAIL -> flagged
        return {"verdict": "FAIL", "reason": "质量不足", "model": "glm-test"}

    monkeypatch.setattr("runtime.benchmark.judge.judge_case", fake_judge)

    batch_id = "b-judge-test"
    run_id = uuid.uuid4().hex[:16]
    with SessionLocal() as s:
        task = Task(id=run_id, tenant_id="t1", user_id="t1_admin_1",
                    scenario_id="zhang_review_v1", scenario_version="1.0.0",
                    status="SUCCEEDED", version=1, input={})
        s.add(task)
        s.add(BenchmarkRun(run_id=run_id, batch_id=batch_id, case_id="t_judge",
                           case_version="1.0.0", model_version="m", harness_version="h",
                           status="PASS", bucket="normal",
                           metrics={"final_status": "SUCCEEDED", "duration_s": 0.5}))
        s.commit()

    # cases 表里造一条临时 case
    with SessionLocal() as s:
        s.add(BenchmarkCase(case_id="t_judge", version="1.0.0", bucket="normal",
                            prompt="复盘", input={}, scenario_id="zhang_review_v1",
                            expected={"terminal_status": "SUCCEEDED"}))
        s.commit()
    try:
        n = run_judge_for_batch(batch_id, "1.0.0")
        assert n == 1
        with SessionLocal() as s:
            from runtime.benchmark.models import BenchmarkRun as BR

            row = s.query(BR).filter(BR.batch_id == batch_id).first()
            assert row.metrics["judge"]["verdict"] == "FAIL"
        rep = report_mod.build_report(SessionLocal(), batch_id)
        assert rep["judge_total"] == 1 and rep["judge_flagged"] == 1
        assert rep["judge_flagged_cases"][0]["case_id"] == "t_judge"
    finally:
        with SessionLocal() as s:
            from runtime.benchmark.models import BenchmarkCase as BC, BenchmarkRun as BR

            s.query(BR).filter(BR.batch_id == batch_id).delete()
            s.query(BC).filter(BC.case_id == "t_judge").delete()
            s.commit()
