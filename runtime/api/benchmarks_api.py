"""Benchmark API (Phase 6, PRD 9.1): 题库/批次/报告。"""
from __future__ import annotations

import threading

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy.orm import Session

from runtime.api.auth import Identity, get_identity
from runtime.benchmark import report as report_mod
from runtime.benchmark import runner as runner_mod
from runtime.benchmark.models import BenchmarkCase, BenchmarkRun
from runtime.db import SessionLocal, get_db

router = APIRouter(prefix="/api/v1/benchmarks", tags=["benchmarks"])


@router.get("/cases")
def list_cases(version: str | None = None, bucket: str | None = None,
               identity: Identity = Depends(get_identity), db: Session = Depends(get_db)):
    q = db.query(BenchmarkCase)
    if version:
        q = q.filter(BenchmarkCase.version == version)
    if bucket:
        q = q.filter(BenchmarkCase.bucket == bucket)
    rows = q.order_by(BenchmarkCase.case_id).all()
    return {
        "total": len(rows),
        "cases": [
            {"case_id": c.case_id, "version": c.version, "bucket": c.bucket,
             "prompt": c.prompt, "scenario_id": c.scenario_id,
             "user_id": (c.input or {}).get("user_id"),
             "expected": c.expected, "fault_injection": c.fault_injection}
            for c in rows
        ],
    }


class BatchCreate(BaseModel):
    case_version: str = "1.0.0"
    model_version: str = "mock-v1"
    harness_version: str = "harness_v1"
    judge_version: str | None = None  # 设置后规则判分之上追加 LLM Judge（FR-34）
    kb_version: str | None = None
    provider: str = "mock"  # mock | real（覆盖 LLM provider，mock 提速）


@router.post("/runs")
def create_run(body: BatchCreate, identity: Identity = Depends(get_identity),
               db: Session = Depends(get_db)):
    # 仅 admin/evaluator 可发起
    if identity.role not in ("admin", "evaluator"):
        raise HTTPException(403, "FORBIDDEN_ROLE")
    try:
        batch_id, n = runner_mod.create_batch(db, case_version=body.case_version,
                                              model_version=body.model_version,
                                              harness_version=body.harness_version,
                                              judge_version=body.judge_version,
                                              kb_version=body.kb_version)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    threading.Thread(target=_run_with_judge,
                     args=(batch_id, body.case_version, body.provider, body.judge_version),
                     daemon=True, name=f"bench-{batch_id}").start()
    return {"batch_id": batch_id, "cases": n, "status": "RUNNING"}


def _run_with_judge(batch_id: str, case_version: str, provider: str,
                    judge_version: str | None) -> None:
    runner_mod.run_batch(batch_id, case_version, provider=provider)
    if judge_version:
        try:
            from runtime.benchmark.judge import run_judge_for_batch

            run_judge_for_batch(batch_id, case_version)
        except Exception:  # noqa: BLE001
            import logging

            logging.getLogger("benchmark.judge").exception("judge failed for %s", batch_id)


@router.get("/runs/{batch_id}/status")
def batch_status(batch_id: str, identity: Identity = Depends(get_identity),
                 db: Session = Depends(get_db)):
    rows = db.query(BenchmarkRun).filter(BenchmarkRun.batch_id == batch_id).all()
    if not rows:
        raise HTTPException(404, "BATCH_NOT_FOUND")
    return {
        "batch_id": batch_id,
        "total": len(rows),
        "by_status": _count(rows, lambda r: r.status),
        "runs": [
            {"case_id": r.case_id, "bucket": r.bucket, "status": r.status,
             "run_id": r.run_id, "verdict_reason": r.verdict_reason}
            for r in rows
        ],
    }


@router.get("/reports")
def get_report(batch_id: str, identity: Identity = Depends(get_identity),
               db: Session = Depends(get_db)):
    return report_mod.build_report(db, batch_id)


def _count(rows, key):
    out: dict[str, int] = {}
    for r in rows:
        k = key(r)
        out[k] = out.get(k, 0) + 1
    return out
