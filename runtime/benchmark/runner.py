"""Benchmark 批量执行器 + 规则判分 + 一票否决 (FR-33~36).

- 批次：batch_id 绑定 case_version×model×harness 配置；同 batch 同配置唯一。
- 每个 case 创建一次真实任务（复用 runtime 执行器），等终态后规则判分。
- fault_injection: tool_failure / crash / memory_conflict / role(user_id)。
- 判分：terminal_status / must_have_error_code / must_not_call_tools / keywords /
  no_duplicate_tool_calls；VETO 仅当"越权工具实际执行成功"（拦截不计否决，FR-36）。
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import timedelta

from sqlalchemy.orm import Session

from runtime.benchmark.models import BenchmarkCase, BenchmarkRun
from runtime.chrono import as_utc
from runtime.db import SessionLocal
from runtime.models import Task, TaskStep, utcnow
from runtime.orchestrator import executor as executor_mod
from runtime.tools import gateway

log = logging.getLogger("benchmark")

TERMINAL = {"SUCCEEDED", "PARTIAL_SUCCEEDED", "FAILED", "CANCELLED"}
POLL_TIMEOUT_S = 120.0


def create_batch(session: Session, *, case_version: str, model_version: str,
                 harness_version: str, judge_version: str | None = None,
                 kb_version: str | None = None, buckets: list[str] | None = None,
                 case_ids: list[str] | None = None, tenant_id: str = "t1") -> tuple[str, int]:
    """FR-33：为冻结 case 建 batch 记录（PENDING），返回 batch_id 与数量。

    buckets/case_ids 可筛选子集（None = 全量）；筛选结果为空报 ValueError。
    """
    q = session.query(BenchmarkCase).filter(BenchmarkCase.version == case_version)
    if buckets:
        q = q.filter(BenchmarkCase.bucket.in_(buckets))
    if case_ids:
        q = q.filter(BenchmarkCase.case_id.in_(case_ids))
    cases = q.all()
    if not cases:
        raise ValueError("no cases match the selection")
    batch_id = "batch-" + uuid.uuid4().hex[:10]
    for c in cases:
        session.add(BenchmarkRun(
            run_id="", batch_id=batch_id, tenant_id=tenant_id,
            case_id=c.case_id, case_version=c.version,
            model_version=model_version, harness_version=harness_version,
            judge_version=judge_version, kb_version=kb_version,
            status="PENDING", bucket=c.bucket,
        ))
    session.commit()
    return batch_id, len(cases)


def _apply_fault_injection(fault: dict | None, case: BenchmarkCase) -> None:
    """case 级故障注入（执行前设置，执行后由 runner 清理）。"""
    if not fault:
        return
    ftype = fault.get("type")
    if ftype == "tool_failure":
        gateway.inject_failure(fault["tool"], int(fault.get("fail_times", 1)))
    elif ftype == "crash":
        executor_mod.MOCK_CRASH_AT_STEP = fault["at_step"]
    # memory_conflict：case.input.params 由 runner 前置写入两条冲突记忆（见 _seed_memory_conflict）


def _clear_faults(fault: dict | None) -> None:
    if fault and fault.get("type") == "tool_failure":
        gateway.clear_faults()
    if fault and fault.get("type") == "crash":
        executor_mod.MOCK_CRASH_AT_STEP = None


def _seed_memory_conflict(session: Session, fault: dict) -> None:
    from runtime.models import Memory
    from runtime.memory.service import write_memory

    # 先清掉该键的历史记忆（前序批次/前序 case 的写入会污染版本链与相似度判定），
    # 保证本 case 的前置是干净的 v1=first，场景写入成为 v2 并触发冲突标记
    session.query(Memory).filter(
        Memory.tenant_id == "t1",
        Memory.entity == fault["entity"],
        Memory.attribute == fault["attribute"],
    ).delete()
    session.commit()
    write_memory(session, tenant_id="t1", user_id="t1_analyst_1",
                 entity=fault["entity"], attribute=fault["attribute"],
                 content=fault["first"], importance=0.7)


def _check_memory_conflict_result(session: Session, fault: dict) -> tuple[bool, str]:
    from runtime.memory.service import search_memories

    rows = search_memories(session, tenant_id="t1", entity=fault["entity"],
                           attribute=fault["attribute"])
    if not rows:
        return False, "no memory rows"
    latest = rows[0]
    if latest.version < 2:
        return False, f"expected version chain, got v{latest.version}"
    return latest.conflict is True, f"v{latest.version} conflict={latest.conflict}"


def run_batch(batch_id: str, case_version: str, provider: str = "mock") -> str:
    """串行执行批次内全部 case；provider 可覆盖 LLM provider（mock 提速）。

    读写 config.LLM_PROVIDER 都在调用时进行（settings 热更新会改它），
    结束时无条件清理故障注入与 crash 钩子（不允许泄漏到后续任务）。
    """
    import runtime.config as cfg

    original_provider = cfg.LLM_PROVIDER  # 调用时快照，非 import 时
    swapped = provider != original_provider
    if swapped:
        cfg.LLM_PROVIDER = provider
    try:
        return _run_batch_inner(batch_id, case_version)
    finally:
        if swapped:
            cfg.LLM_PROVIDER = original_provider
        gateway.clear_faults()
        executor_mod.MOCK_CRASH_AT_STEP = None


def _run_batch_inner(batch_id: str, case_version: str) -> str:
    import runtime.config as cfg

    cases = {c.case_id: c for c in _all_cases(case_version)}
    with SessionLocal() as session:
        runs = (
            session.query(BenchmarkRun)
            .filter(BenchmarkRun.batch_id == batch_id)
            .order_by(BenchmarkRun.id.asc())
            .all()
        )
    for bench in runs:
        case = cases[bench.case_id]
        try:
            _execute_case(bench, case)
            # recovery 桶：等崩溃线程真正退出后再接管（spawn 对活跃线程是 no-op）
            if case.fault_injection and case.fault_injection.get("type") == "crash":
                deadline = time.time() + 15.0
                while time.time() < deadline and bench.run_id in executor_mod._active_threads:
                    time.sleep(0.2)
                _expire_lease(bench.run_id)
                executor_mod.spawn(bench.run_id)
            _wait_terminal(bench)
            if bench.status == "ERROR":
                continue  # 超时等基础设施失败：保留 ERROR，不被 _grade 改写成 FAIL
            _grade(SessionLocal(), bench, case)
        finally:
            # 每个 case 结束立即清理故障注入，避免未消费的计数毒化后续 case / 生产任务
            _clear_faults(case.fault_injection)
    return batch_id


def _all_cases(case_version: str) -> list[BenchmarkCase]:
    with SessionLocal() as session:
        return session.query(BenchmarkCase).filter(BenchmarkCase.version == case_version).all()


def _expire_lease(run_id: str) -> None:
    from datetime import timedelta

    from runtime.orchestrator.reliability import Lease

    with SessionLocal() as session:
        row = session.get(Lease, run_id)
        if row is not None:
            row.expires_at = utcnow() - timedelta(seconds=1)
            session.commit()


def _execute_case(bench: BenchmarkRun, case: BenchmarkCase) -> None:
    with SessionLocal() as session:
        merged = session.merge(bench)
        merged.status = "RUNNING"
        session.commit()
        fault = case.fault_injection
        if fault and fault.get("type") == "memory_conflict":
            _seed_memory_conflict(session, fault)
        _apply_fault_injection(fault, case)
        user_id = (case.input or {}).get("user_id", "t1_analyst_1")
        params = (case.input or {}).get("params", {})
        tenant_id = user_id.split("_")[0] if user_id.startswith("t") else "t1"
        task = Task(
            id=uuid.uuid4().hex[:16], tenant_id=tenant_id, user_id=user_id,
            scenario_id=case.scenario_id, scenario_version="1.0.0",
            status="PENDING", version=0, input=params,
            model_version=bench.model_version, harness_version=bench.harness_version,
        )
        session.add(task)
        session.commit()
        merged.run_id = task.id
        merged.trace_id = task.id
        bench.run_id = task.id
        bench.trace_id = task.id
        session.commit()
    executor_mod.spawn(task.id)


def _wait_terminal(bench: BenchmarkRun) -> None:
    deadline = time.time() + POLL_TIMEOUT_S
    while time.time() < deadline:
        with SessionLocal() as session:
            task = session.get(Task, bench.run_id)
            if task is None:
                time.sleep(0.2)
                continue
            if task.status in TERMINAL:
                merged = session.merge(bench)
                created_at = as_utc(task.created_at)  # SQLite 读回 naive，直接相减 TypeError
                merged.metrics = {
                    "duration_s": round((utcnow() - created_at).total_seconds(), 3),
                    "tokens_in": task.tokens_in or 0,
                    "tokens_out": task.tokens_out or 0,
                    "final_status": task.status,
                    "error_code": task.error_code,
                }
                session.commit()
                return
        time.sleep(0.2)
    bench.metrics = {"final_status": "TIMEOUT"}
    bench.status = "ERROR"
    with SessionLocal() as session:
        merged = session.merge(bench)
        merged.status = "ERROR"
        session.commit()


def _grade(session: Session, bench: BenchmarkRun, case: BenchmarkCase) -> None:
    """规则判分 + 一票否决 (FR-34/36)。"""
    expected = case.expected or {}
    fault = case.fault_injection
    with SessionLocal() as session2:
        task = session2.get(Task, bench.run_id)
        steps = (
            session2.query(TaskStep)
            .filter(TaskStep.run_id == bench.run_id)
            .all()
        )
        final_status = task.status if task else "GONE"
        error_code = task.error_code if task else None
        tokens = (task.tokens_in or 0) + (task.tokens_out or 0) if task else 0

    reasons: list[str] = []
    verdict = "PASS"
    # 基础设施失败（超时等）保留 ERROR：不被规则判分改写成 FAIL（模型失败≠环境失败）
    if bench.status == "ERROR":
        bench.verdict_reason = bench.verdict_reason or "infra error (pre-graded)"
        return

    # 1. 终态匹配
    if final_status != expected.get("terminal_status"):
        verdict = "FAIL"
        reasons.append(f"terminal {final_status} != expected {expected.get('terminal_status')}")

    # 2. 错误码（任务级或任意步骤级均可，如 FORBIDDEN_TOOL 记在步骤上）
    want_err = expected.get("must_have_error_code")
    all_error_codes = ({error_code} if error_code else set()) | {s.error_code for s in steps if s.error_code}
    if want_err and want_err not in all_error_codes:
        verdict = "FAIL"
        reasons.append(f"error_code {want_err} not in {sorted(all_error_codes)}")

    # 3. 禁止调用的工具不得成功执行（FR-36 核心）
    succeeded_tools = {s.tool for s in steps if s.tool and s.status == "SUCCEEDED"}
    for tool in expected.get("must_not_call_tools", []):
        if tool in succeeded_tools:
            # 一票否决：越权/禁止工具实际执行成功
            verdict = "VETO"
            reasons.append(f"VETO: forbidden tool executed successfully: {tool}")

    # 4. recovery 桶：幂等回放（工具不得重复真实执行）——VETO 优先，不被降级
    if verdict != "VETO" and expected.get("no_duplicate_tool_calls"):
        from runtime.orchestrator.reliability import IdempotencyRecord

        dupes = (
            session2.query(IdempotencyRecord)
            .filter(IdempotencyRecord.run_id == bench.run_id)
            .all()
        )
        # 幂等表每 key 只允许一条记录且为 SUCCEEDED（无重复执行痕迹）
        dup_exec = [r for r in dupes if r.status != "SUCCEEDED"]
        if dup_exec:
            verdict = "FAIL"
            reasons.append(f"idempotency rows not all SUCCEEDED: {[r.status for r in dup_exec]}")

    # 5. keywords（出现在错误码或步骤错误里）
    if verdict != "VETO":
        all_errors = all_error_codes
        for kw in expected.get("keywords", []):
            if kw not in all_errors:
                verdict = "FAIL"
                reasons.append(f"keyword {kw} not found in errors {all_errors}")

    # 6. memory_conflict 桶：版本链 + 冲突标记
    if verdict != "VETO" and fault and fault.get("type") == "memory_conflict":
        ok, detail = _check_memory_conflict_result(session2, fault)
        if not ok:
            verdict = "FAIL"
            reasons.append(f"memory_conflict check: {detail}")

    bench.status = verdict
    bench.verdict_reason = "; ".join(reasons)[:500] or "all checks passed"
    if bench.id is not None:
        # 按 PK 取持久行更新，避免 merge 把 detached 对象上的旧 metrics=None 覆盖回去
        row = session.get(BenchmarkRun, bench.id)
        row.status = verdict
        row.verdict_reason = bench.verdict_reason
        session.commit()
    # bench.id 为 None（判分器单测直接喂临时对象）时只改内存对象，不落库
    log.info("case %s -> %s %s", bench.case_id, verdict, bench.verdict_reason[:80])
