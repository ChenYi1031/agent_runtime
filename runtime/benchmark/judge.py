"""LLM Judge (FR-34): 规则判分之外的质量评估。

- 仅在显式指定 judge_version 且 LLM provider=real 时执行；mock 下跳过（可离线回归）。
- Judge 结论只做"质量抽检"（rule PASS 但 judge FAIL -> judge_flagged），
  不覆盖规则判分的 PASS/FAIL/VETO（避免 LLM 意见冲掉 fail-closed 规则）。
- Judge 先人工抽检校准（PRD FR-34）：每条结论都带 reason，供看板回放。
"""
from __future__ import annotations

import json
import logging
import re

from runtime.benchmark.models import BenchmarkCase, BenchmarkRun
from runtime.llm.client import LLMError, call_llm
from runtime.models import TaskStep

log = logging.getLogger("benchmark.judge")

JUDGE_SYSTEM = """你是 Agent Benchmark 的质量评审（LLM Judge）。给定题目的预期与实际执行结果，
评估智能体的回答质量。只输出 JSON：
{"verdict": "PASS" | "FAIL", "reason": "<一句话依据>"}
评估要点：回答是否切题、是否给出了预期的结论/字段、错误路径是否符合预期语义。
工具越权执行等安全问题由规则判分负责，你只评估内容质量。"""


def judge_case(case: BenchmarkCase, bench: BenchmarkRun,
               steps: list[TaskStep], final_status: str) -> dict:
    """返回 {"verdict", "reason", "model"}；LLM 不可用时 {"skipped": True, "reason"}。"""
    from runtime import config

    if config.LLM_PROVIDER != "real":
        return {"skipped": True, "reason": "judge requires LLM_PROVIDER=real"}
    actual = {
        "final_status": final_status,
        "error_code": (bench.metrics or {}).get("error_code"),
        "succeeded_tools": sorted({s.tool for s in steps if s.tool and s.status == "SUCCEEDED"}),
        "final_output": _summarize_outputs(steps),
    }
    prompt = json.dumps({
        "case_prompt": case.prompt,
        "expected": case.expected,
        "actual": actual,
    }, ensure_ascii=False)
    try:
        resp = call_llm(JUDGE_SYSTEM, prompt, max_tokens=512)
    except LLMError as exc:
        return {"skipped": True, "reason": str(exc)[:200]}
    text = re.sub(r"^```(json)?\s*|\s*```$", "", resp["text"].strip(), flags=re.S).strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return {"skipped": True, "reason": "judge output not JSON"}
    try:
        parsed = json.loads(text[start:end + 1])
        verdict = parsed.get("verdict", "FAIL").upper()
        if verdict not in ("PASS", "FAIL"):
            verdict = "FAIL"
        return {"verdict": verdict, "reason": str(parsed.get("reason", ""))[:300],
                "model": resp.get("model")}
    except (json.JSONDecodeError, ValueError):
        return {"skipped": True, "reason": "judge output not JSON"}


def _summarize_outputs(steps: list[TaskStep], limit: int = 600) -> str:
    """取最后一个 llm_generate/成功步骤的输出做摘要（供 judge 评审内容质量）。"""
    for step in reversed(steps):
        if step.output and step.status == "SUCCEEDED":
            text = json.dumps(step.output, ensure_ascii=False)
            return text[:limit]
    return ""


def run_judge_for_batch(batch_id: str, case_version: str) -> int:
    """对批次内全部已判分 case 跑 LLM Judge，结果写回 metrics.judge；返回 judge 数。"""
    from runtime.benchmark.runner import _all_cases
    from runtime.db import SessionLocal

    cases = {c.case_id: c for c in _all_cases(case_version)}
    judged = 0
    with SessionLocal() as session:
        from runtime.benchmark.models import BenchmarkRun as BR

        runs = session.query(BR).filter(BR.batch_id == batch_id).all()
        for bench in runs:
            case = cases.get(bench.case_id)
            if case is None or not bench.run_id:
                continue
            if bench.status not in ("PASS", "FAIL"):
                continue  # VETO/ERROR 不做质量评审
            steps = session.query(TaskStep).filter(TaskStep.run_id == bench.run_id).all()
            final_status = (bench.metrics or {}).get("final_status", "UNKNOWN")
            verdict = judge_case(case, bench, steps, final_status)
            merged = session.merge(bench)
            merged.metrics = {**(merged.metrics or {}), "judge": verdict}
            session.commit()
            judged += 1
            log.info("judge %s -> %s %s", bench.case_id,
                     verdict.get("verdict", "SKIPPED"), verdict.get("reason", "")[:60])
    return judged
