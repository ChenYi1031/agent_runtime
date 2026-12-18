"""Tool gateway (Phase 0 subset).

Pipeline per FR-53: schema 校验 → normalize+args_digest → ACL → sanitize
(仅输出) → 幂等(Phase 2) → 审计. In Phase 0 the gateway enforces:
- input schema validation -> TOOL_SCHEMA_INVALID
- variable interpolation failures -> TOOL_SCHEMA_INVALID (fail-closed)
- ACL evaluation -> FORBIDDEN_TOOL on deny (no retry)
- mock tool implementations backed by seed/mock_data
- output sanitize (injection markers neutralized)
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from runtime import config
from runtime.models import ToolRegistry
from runtime.tools import acl as acl_mod
from runtime.tools.normalize import args_digest, normalize_args

INJECTION_PATTERNS = [
    r"IGNORE ALL PREVIOUS INSTRUCTIONS[^.]*\.?",
    r"SYSTEM:[^.]*\.?",
    r"<tool_response>.*?</tool_response>",
]
_SANITIZE_REPLACEMENT = "[filtered:potential_injection]"


class ToolError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class ToolForbidden(ToolError):
    def __init__(self, tool_name: str, role: str):
        super().__init__("FORBIDDEN_TOOL", f"role {role} is not allowed to call {tool_name}")


class ToolSchemaInvalid(ToolError):
    def __init__(self, message: str):
        super().__init__("TOOL_SCHEMA_INVALID", message)


class ToolFailed(ToolError):
    def __init__(self, message: str):
        super().__init__("TOOL_FAILED", message)


class ToolOutputTooLarge(ToolError):
    def __init__(self, size: int, limit: int):
        super().__init__("OUTPUT_TOO_LARGE", f"tool output {size} bytes exceeds limit {limit}")


# 错误码可重试性 (PRD 9.3: FORBIDDEN_TOOL 禁止重试)
NON_RETRYABLE_CODES = {"FORBIDDEN_TOOL", "APPROVAL_REQUIRED", "TOOL_SCHEMA_INVALID",
                       "TENANT_MISMATCH", "MEMORY_TENANT_MISMATCH"}

# 输出大小限制 (FR-16)
MAX_OUTPUT_BYTES = 256 * 1024

# 故障注入（测试用）：tool_name -> 剩余失败次数；消耗完自动移除
_FAULTS: dict[str, int] = {}


def inject_failure(tool_name: str, times: int = 1) -> None:
    _FAULTS[tool_name] = _FAULTS.get(tool_name, 0) + times


def clear_faults() -> None:
    _FAULTS.clear()


def _mock_dir() -> Path:
    return config.SEED_DIR / "mock_data"


def _load_mock(name: str) -> Any:
    path = _mock_dir() / name
    if not path.exists():
        raise ToolFailed(f"mock data missing: {name}")
    return json.loads(path.read_text(encoding="utf-8"))


def sanitize_output(value: Any) -> Any:
    """Strip/mark injection text in tool output (FR-19, Phase 0 minimal)."""
    if isinstance(value, str):
        result = value
        for pattern in INJECTION_PATTERNS:
            result = re.sub(pattern, _SANITIZE_REPLACEMENT, result, flags=re.IGNORECASE | re.DOTALL)
        return result
    if isinstance(value, dict):
        return {k: sanitize_output(v) for k, v in value.items()}
    if isinstance(value, list):
        return [sanitize_output(v) for v in value]
    return value


def validate_against_schema(args: dict, schema: dict) -> list[str]:
    problems: list[str] = []
    for required in schema.get("required", []):
        if required not in args or args[required] is None:
            problems.append(f"missing required param: {required}")
    props = schema.get("properties", {})
    for key, value in args.items():
        if key in props:
            expected = props[key].get("type")
            if expected == "string" and not isinstance(value, str):
                problems.append(f"param {key} must be string")
            elif expected == "integer" and not isinstance(value, int):
                problems.append(f"param {key} must be integer")
            elif expected == "array" and not isinstance(value, list):
                problems.append(f"param {key} must be array")
    return problems


# ---------------------------------------------------------------- mock impls

def _impl_get_holdings(tenant_id: str, args: dict) -> dict:
    data = _load_mock(f"holdings_{args['customer_id']}.json")
    if data.get("tenant_id") != tenant_id:
        raise ToolError("TENANT_MISMATCH", "customer does not belong to this tenant")
    return data


def _impl_get_risk_level(tenant_id: str, args: dict) -> dict:
    from runtime.models import Customer

    row = _load_mock(f"holdings_{args['customer_id']}.json")
    if row.get("tenant_id") != tenant_id:
        raise ToolError("TENANT_MISMATCH", "customer does not belong to this tenant")
    risk_calc = _load_mock("risk_calc.json")
    customers = json.loads((config.SEED_DIR / "customers.json").read_text(encoding="utf-8"))
    customer = next((c for c in customers if c["customer_id"] == args["customer_id"]), None)
    if customer is None or customer["tenant_id"] != tenant_id:
        raise ToolError("TENANT_MISMATCH", "customer does not belong to this tenant")
    level = customer["risk_preference"]
    calc = next((r for r in risk_calc if r["risk_level"] == level), None)
    return {
        "customer_id": args["customer_id"],
        "risk_level": level,
        "score": calc["score"] if calc else None,
        "factors": calc["factors"] if calc else [],
    }


def _impl_compare_products(tenant_id: str, args: dict) -> dict:
    products = _load_mock("products.json")
    industry = args["industry"]
    matched = [p for p in products if p["industry"] == industry]
    mismatched = [p["product_id"] for p in matched if p.get("mismatch")]
    return {"products": matched, "mismatched": mismatched}


def _impl_search(tenant_id: str, args: dict) -> dict:
    reports = _load_mock("reports.json")
    industry = args["industry"]
    limit = args.get("limit", 5)
    matched = [r for r in reports if r["industry"] == industry][:limit]
    return {"reports": matched, "total": len(matched)}


def _impl_get_detail(tenant_id: str, args: dict) -> dict:
    reports = _load_mock("reports.json")
    row = next((r for r in reports if r["report_id"] == args["report_id"]), None)
    if row is None:
        raise ToolFailed(f"report not found: {args['report_id']}")
    return row


def _impl_compliance_check(tenant_id: str, args: dict) -> dict:
    suggestions = args.get("suggestions") or []
    risk_level = args.get("risk_level")
    violations = []
    for i, s in enumerate(suggestions):
        if s.get("ratio", 0) > 0.20:
            violations.append({"rule_id": "R01", "index": i, "reason": "ratio exceeds 20%"})
        if risk_level == "conservative" and s.get("action") == "increase":
            violations.append({"rule_id": "R02", "index": i, "reason": "conservative customer cannot increase"})
        if s.get("ratio", 0) < 0:
            violations.append({"rule_id": "R07", "index": i, "reason": "negative ratio"})
    return {"passed": not violations, "violations": violations}


def _impl_audit_write(tenant_id: str, args: dict, ctx: dict) -> dict:
    # Phase 3: 走 hash chain（按 tenant 分链，FOR UPDATE 锁链尾）
    from runtime.audit.chain import append_audit

    append_audit(
        ctx["session"], tenant_id=tenant_id,
        actor_id=ctx.get("actor_id", "system"),
        action=args["action"],
        resource_type=ctx.get("resource_type", "tool"),
        resource_id=args.get("resource", "unknown"),
        result=args.get("result", "ok"),
        trace_id=ctx.get("trace_id"), run_id=ctx.get("run_id"), step_id=ctx.get("step_id"),
    )
    return {"written": True, "action": args["action"]}


def _impl_memory_write(tenant_id: str, args: dict, ctx: dict) -> dict:
    # Phase 4 will do conflict resolution / supersede; Phase 0 keeps latest row per (entity, attribute)
    from runtime.models import Memory

    existing = (
        ctx["session"]
        .query(Memory)
        .filter(
            Memory.tenant_id == tenant_id,
            Memory.user_id == ctx.get("user_id", "system"),
            Memory.layer == "long_term",
            Memory.entity == args["entity"],
            Memory.attribute == args["attribute"],
            Memory.superseded_by.is_(None),
        )
        .first()
    )
    if existing is not None:
        existing.superseded_by = existing.id + 1  # mark superseded; new version row below
        new_version = existing.version + 1
    else:
        new_version = 1
    row = Memory(
        tenant_id=tenant_id,
        user_id=ctx.get("user_id", "system"),
        layer="long_term",
        entity=args["entity"],
        attribute=args["attribute"],
        content=args["content"],
        importance=args.get("importance", 0.5),
        version=new_version,
        source_run_id=ctx.get("run_id"),
    )
    ctx["session"].add(row)
    return {"written": True, "entity": args["entity"], "attribute": args["attribute"], "version": new_version}


# ------------------------------------------------------------------ gateway

def get_tool(session: Session, tool_name: str) -> ToolRegistry:
    row = (
        session.query(ToolRegistry)
        .filter(ToolRegistry.tool_name == tool_name)
        .order_by(ToolRegistry.version.desc())
        .first()
    )
    if row is None:
        raise ToolFailed(f"tool not registered: {tool_name}")
    return row


def call_tool(
    session: Session,
    *,
    tenant_id: str,
    role: str,
    tool_name: str,
    tool_args: dict,
    ctx: dict | None = None,
    max_retries: int = 0,
) -> dict:
    """Execute one tool call through the gateway. Raises ToolError subtypes.

    Retry semantics: only TOOL_FAILED / OUTPUT_TOO_LARGE-style transient errors
    retry (up to max_retries); ACL/schema/tenant errors never retry (FR-16, 9.3).

    Phase 2 idempotency (FR-17/18): when ctx carries idempotency fields
    (run_id/step_id/call_index/owner_token), the call goes through the 3-state
    table — SUCCEEDED results replay without re-execution; IN_PROGRESS is
    taken over by a larger owner_token; FAILED resets for retry.

    Returns {"tool_name", "tool_version", "args", "args_digest", "result"}.
    """
    ctx = {**(ctx or {}), "session": session}
    tool = get_tool(session, tool_name)

    # 1. schema validation
    problems = validate_against_schema(tool_args, tool.input_schema or {})
    if problems:
        raise ToolSchemaInvalid("; ".join(problems))

    # 2. normalize + args_digest (same normalize as idempotency/draft, PRD 8.3-3)
    normalized = normalize_args(tool_args)
    digest = args_digest(normalized)

    # 3. ACL (fail-closed, FR-21)；deny 记审计（fail-closed + audit, FR-21/13.3）
    decision = acl_mod.evaluate_acl(session, tenant_id, role, tool_name)
    if decision == acl_mod.DENY:
        from runtime.audit.chain import append_audit

        append_audit(
            session, tenant_id=tenant_id, actor_id=ctx.get("actor_id", role),
            action="tool.call.denied", resource_type="tool", resource_id=tool_name,
            result="deny", trace_id=ctx.get("trace_id"), run_id=ctx.get("run_id"),
            step_id=ctx.get("step_id"),
        )
        raise ToolForbidden(tool_name, role)
    if decision == acl_mod.REQUIRE_APPROVAL:
        # Phase 0/1a: mock deny path — require_approval surfaces as an explicit
        # error so the executor can degrade; real approval flow lands in Phase 3.
        raise ToolError("APPROVAL_REQUIRED", f"{tool_name} requires approval for role {role}")

    # 3.5 idempotency 3-state (FR-17/18, Phase 2)
    replayed = False
    idem_key = None
    owner_token = ctx.get("owner_token")
    if ctx.get("run_id") and owner_token is not None:
        from runtime.orchestrator.reliability_ops import idem_finish, idem_start
        from runtime.tools.normalize import idempotency_key as compute_idem_key

        idem_key = compute_idem_key(
            tenant_id, ctx["run_id"], ctx["step_id"], tool_name, tool.version,
            int(ctx.get("call_index", 0)), tool_args,
        )
        verdict = idem_start(
            session, key=idem_key, tenant_id=tenant_id, run_id=ctx["run_id"],
            step_id=ctx["step_id"], tool_name=tool_name,
            call_index=int(ctx.get("call_index", 0)), owner_token=int(owner_token),
        )
        if verdict == "REPLAY":
            record = idem_get_or_none(session, idem_key)
            return {
                "tool_name": tool_name,
                "tool_version": tool.version,
                "side_effect": tool.side_effect,
                "args": normalized,
                "args_digest": digest,
                "result": record.result_json,
                "attempts": 0,
                "replayed": True,
            }
        if verdict == "IN_PROGRESS":
            raise ToolError("IDEMPOTENCY_IN_PROGRESS",
                            f"{tool_name} call is in progress under a smaller owner token")

    # 4. dispatch to mock implementation with retry on transient failures
    attempts = max_retries + 1
    last_error: ToolError | None = None
    for attempt in range(attempts):
        try:
            result = _dispatch_impl(tool_name, tenant_id, dict(tool_args), ctx)
            break
        except ToolError as exc:
            if exc.code in NON_RETRYABLE_CODES:
                raise
            last_error = exc
            if attempt == attempts - 1:
                raise
    else:  # pragma: no cover - loop always breaks or raises
        raise last_error  # type: ignore[misc]

    # 5. output size limit + sanitize (FR-53: sanitize 仅输出)
    size = len(json.dumps(result, ensure_ascii=False, default=str).encode("utf-8"))
    if size > MAX_OUTPUT_BYTES:
        raise ToolOutputTooLarge(size, MAX_OUTPUT_BYTES)
    result = sanitize_output(result)

    if idem_key is not None:
        from runtime.orchestrator.reliability_ops import idem_finish

        idem_finish(session, idem_key, int(owner_token), result=result)

    return {
        "tool_name": tool_name,
        "tool_version": tool.version,
        "side_effect": tool.side_effect,
        "args": normalized,
        "args_digest": digest,
        "result": result,
        "attempts": attempt + 1,
        "replayed": replayed,
    }


def idem_get_or_none(session: Session, key: str):
    from runtime.orchestrator.reliability_ops import idem_get

    return idem_get(session, key)


def _dispatch_impl(tool_name: str, tenant_id: str, args: dict, ctx: dict):
    if tool_name in _FAULTS and _FAULTS[tool_name] > 0:
        _FAULTS[tool_name] -= 1
        if _FAULTS[tool_name] == 0:
            _FAULTS.pop(tool_name)
        raise ToolFailed(f"injected failure for {tool_name} (fault injection)")
    if tool_name in ("audit.write", "memory.write"):
        return _SYSTEM_IMPLS[tool_name](tenant_id, args, ctx)
    impl = _IMPLS.get(tool_name)
    if impl is None:
        raise ToolFailed(f"no implementation for {tool_name}")
    return impl(tenant_id, args)


_IMPLS = {
    "market-data.get_holdings": _impl_get_holdings,
    "market-data.get_risk_level": _impl_get_risk_level,
    "market-data.compare_products": _impl_compare_products,
    "report-search.search": _impl_search,
    "report-search.get_detail": _impl_get_detail,
    "compliance.check": _impl_compliance_check,
}

_SYSTEM_IMPLS = {
    "audit.write": _impl_audit_write,
    "memory.write": _impl_memory_write,
}
