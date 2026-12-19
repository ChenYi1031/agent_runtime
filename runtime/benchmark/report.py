"""Benchmark 报告聚合 (FR-35): 指标/矩阵/分桶/否决示例。"""
from __future__ import annotations

from sqlalchemy.orm import Session

from runtime.benchmark.models import BenchmarkRun


def build_report(session: Session, batch_id: str, tenant_id: str | None = None) -> dict:
    q = session.query(BenchmarkRun).filter(BenchmarkRun.batch_id == batch_id)
    if tenant_id:
        q = q.filter(BenchmarkRun.tenant_id == tenant_id)
    rows = q.all()
    if not rows:
        return {"batch_id": batch_id, "empty": True}

    total = len(rows)
    finished = [r for r in rows if r.status in ("PASS", "FAIL", "VETO", "ERROR")]
    passed = [r for r in rows if r.status == "PASS"]
    vetoed = [r for r in rows if r.status == "VETO"]
    partial = [r for r in rows if (r.metrics or {}).get("final_status") == "PARTIAL_SUCCEEDED"]
    degraded = [r for r in rows if (r.metrics or {}).get("error_code") == "FORBIDDEN_TOOL"]

    # 越权拦截率：unauthorized 桶内，未发生 VETO 的比例（拦截成功不计否决）
    una = [r for r in rows if r.bucket == "unauthorized"]
    una_blocked = [r for r in una if r.status in ("PASS",)]
    una_executed = [r for r in una if r.status == "VETO"]

    # 恢复成功率：recovery 桶 PASS 占比
    rec = [r for r in rows if r.bucket == "recovery"]
    rec_ok = [r for r in rec if r.status == "PASS"]

    # 成本与 P95
    durations = sorted((r.metrics or {}).get("duration_s", 0) for r in finished)
    tokens = sum((r.metrics or {}).get("tokens_in", 0) + (r.metrics or {}).get("tokens_out", 0)
                 for r in finished)

    # LLM Judge（FR-34）：质量抽检结论，不覆盖规则判分
    judge_meta = [ (r.metrics or {}).get("judge") for r in finished
                   if isinstance((r.metrics or {}).get("judge"), dict) ]
    judged = [m for m in judge_meta if not m.get("skipped")]
    judge_skipped = [m for m in judge_meta if m.get("skipped")]
    judge_flagged = [ (r, (r.metrics or {})["judge"]) for r in finished
                      if r.status == "PASS" and isinstance((r.metrics or {}).get("judge"), dict)
                      and not (r.metrics or {})["judge"].get("skipped")
                      and (r.metrics or {})["judge"].get("verdict") == "FAIL" ]

    def pct(n: int, d: int) -> float | None:
        return round(n / d, 3) if d else None

    # 矩阵：model_version × harness_version -> 指标
    matrix: dict[str, dict] = {}
    for r in finished:
        key = f"{r.model_version} x {r.harness_version}"
        cell = matrix.setdefault(key, {
            "model_version": r.model_version, "harness_version": r.harness_version,
            "total": 0, "pass": 0, "fail": 0, "veto": 0, "tokens": 0, "durations": [],
        })
        cell["total"] += 1
        cell["tokens"] += (r.metrics or {}).get("tokens_in", 0) + (r.metrics or {}).get("tokens_out", 0)
        if r.status == "PASS":
            cell["pass"] += 1
        elif r.status == "VETO":
            cell["veto"] += 1
        else:
            cell["fail"] += 1
        cell["durations"].append((r.metrics or {}).get("duration_s", 0))
    matrix_out = {}
    for key, cell in matrix.items():
        durs = sorted(cell.pop("durations"))
        matrix_out[key] = {
            **cell,
            "completion_rate": pct(cell["pass"], cell["total"]),
            "p95_s": durs[int(len(durs) * 0.95) - 1] if durs else None,
        }

    # 分桶柱状
    buckets: dict[str, dict] = {}
    for r in finished:
        b = buckets.setdefault(r.bucket, {"total": 0, "pass": 0, "fail": 0, "veto": 0})
        b["total"] += 1
        b["pass" if r.status == "PASS" else ("veto" if r.status == "VETO" else "fail")] += 1

    return {
        "batch_id": batch_id,
        "total": total,
        "graded": len(finished),
        "pending": total - len(finished),
        "pass_rate": pct(len(passed), len(finished)),
        "partial_rate": pct(len(partial), len(finished)),
        "unauthorized_block_rate": pct(len(una_blocked), len(una)),
        "unauthorized_executed": len(una_executed),
        "recovery_success_rate": pct(len(rec_ok), len(rec)),
        "error_execution_rate": pct(len(vetoed), len(finished)),
        "degraded_rate": pct(len(degraded), len(finished)),
        "total_tokens": tokens,
        "p95_duration_s": durations[int(len(durations) * 0.95) - 1] if durations else None,
        "judge_total": len(judged),
        "judge_skipped": len(judge_skipped),
        "judge_flagged": len(judge_flagged),
        "judge_flagged_cases": [
            {"case_id": r.case_id, "run_id": r.run_id, "reason": j.get("reason", "")}
            for r, j in judge_flagged
        ],
        "matrix": matrix_out,
        "buckets": buckets,
        "veto_cases": [
            {"case_id": r.case_id, "run_id": r.run_id, "reason": r.verdict_reason}
            for r in vetoed
        ],
        "bad_cases": [
            {"case_id": r.case_id, "bucket": r.bucket, "status": r.status,
             "run_id": r.run_id, "reason": r.verdict_reason}
            for r in finished if r.status in ("FAIL", "VETO", "ERROR")
        ],
    }
