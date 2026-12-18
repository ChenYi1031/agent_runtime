"""normalize_args / canonical_json / args_digest / idempotency key.

Shared by: tool gateway (args_digest), idempotency key (FR-17), draft_digest
(s6a), seed generation and validate_seed.py — everyone MUST reuse this module
(PRD 8.3-3).

Normalization rules (PRD 14 测试计划):
- dict: recurse; keys whose value is None are dropped (missing key == null);
  key order irrelevant (canonical dump sorts keys);
- list: recurse, order preserved;
- str: stripped of leading/trailing whitespace; case-SENSITIVE ("A" != "a");
- bool: distinct from int (True != 1);
- float that is integral becomes int (1.0 == 1);
- datetime/date: converted to UTC ISO-8601.
"""
import hashlib
import json
from datetime import date, datetime, timezone
from typing import Any


def normalize_args(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key in sorted(value.keys()):
            v = value[key]
            if v is None:
                continue  # null == missing key
            result[str(key)] = normalize_args(v)
        return result
    if isinstance(value, (list, tuple)):
        return [normalize_args(item) for item in value]
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, bool):
        return value  # must check before int (bool is a subclass of int)
    if isinstance(value, datetime):
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float):
        if value.is_integer():
            return int(value)
        return value
    if value is None:
        return None  # only reachable inside lists; dict values are dropped
    return value


def canonical_json(value: Any) -> str:
    return json.dumps(normalize_args(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def args_digest(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def idempotency_key(
    tenant_id: str,
    run_id: str,
    step_id: str,
    tool_name: str,
    tool_version: str,
    call_index: int,
    tool_args: Any,
) -> str:
    """hash(tenant+run_id+step_id+tool_name+tool_version+call_index+normalize_args) (FR-17)."""
    payload = {
        "tenant_id": tenant_id,
        "run_id": run_id,
        "step_id": step_id,
        "tool_name": tool_name,
        "tool_version": tool_version,
        "call_index": int(call_index),
        "args": normalize_args(tool_args),
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()
