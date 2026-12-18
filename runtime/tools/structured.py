"""结构化输出解析与三级降级 (FR-12): raw_parse -> json_repair -> fallback.

- validate_structured(value, schema): minimal JSON-Schema-ish check for
  object/required/type of top-level fields (same style as gateway.validate_against_schema).
- parse_structured(raw, schema): 三级降级。
  L1 raw_parse: 值已是 dict/list -> 直接校验；str -> json.loads。
  L2 json_repair: 去除 markdown 代码栅栏、截取首个 {...}/[...]、
     修复尾逗号/单引号后再次 loads。
  L3 fallback: 返回 LowConfidenceParse，由调用方转人工 (Phase 1a: step FAILED,
     Phase 5 WAITING_HUMAN)。
"""
from __future__ import annotations

import json
import re
from typing import Any


class LowConfidenceParse(Exception):
    """L3 兜底：低置信解析，需转人工。"""


_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)


def validate_structured(value: Any, schema: dict | None) -> list[str]:
    if not schema:
        return []
    problems: list[str] = []
    expected = schema.get("type")
    if expected == "object" and not isinstance(value, dict):
        return [f"expected object, got {type(value).__name__}"]
    if expected == "array" and not isinstance(value, list):
        return [f"expected array, got {type(value).__name__}"]
    if isinstance(value, dict):
        for required in schema.get("required", []):
            if required not in value or value[required] is None:
                problems.append(f"missing required field: {required}")
        props = schema.get("properties", {})
        checkers = {
            "string": lambda x: isinstance(x, str),
            "integer": lambda x: isinstance(x, int) and not isinstance(x, bool),
            "number": lambda x: isinstance(x, (int, float)) and not isinstance(x, bool),
            "boolean": lambda x: isinstance(x, bool),
            "array": lambda x: isinstance(x, list),
            "object": lambda x: isinstance(x, dict),
        }
        for key, spec in props.items():
            if key not in value or value[key] is None:
                continue
            check = checkers.get(spec.get("type"))
            if check and not check(value[key]):
                problems.append(f"field {key}: expected {spec.get('type')}")
    return problems


def _json_repair(text: str) -> str:
    text = _CODE_FENCE_RE.sub(r"\1", text).strip()
    # 截取首个平衡的 {...} 或 [...]
    for opener, closer in (("{", "}"), ("[", "]")):
        start = text.find(opener)
        if start != -1:
            depth = 0
            for i in range(start, len(text)):
                if text[i] == opener:
                    depth += 1
                elif text[i] == closer:
                    depth -= 1
                    if depth == 0:
                        text = text[start:i + 1]
                        break
            break
    text = re.sub(r",\s*([}\]])", r"\1", text)  # 尾逗号
    text = text.replace("'", '"')  # 单引号
    return text


def parse_structured(raw: Any, schema: dict | None) -> dict:
    """三级降级解析。返回 {"value": ..., "level": raw_parse|json_repair, "problems": [...]}。

    三级仍失败 -> raise LowConfidenceParse（调用方转人工/失败）。
    """
    # L1 raw_parse
    value = raw
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            value = None
    if value is not None:
        problems = validate_structured(value, schema)
        if not problems:
            return {"value": value, "level": "raw_parse", "problems": []}
        level1_problems = problems
    else:
        level1_problems = ["L1 raw_parse: not valid JSON/structure"]

    # L2 json_repair
    text = raw if isinstance(raw, str) else json.dumps(raw, ensure_ascii=False)
    try:
        repaired = json.loads(_json_repair(text))
    except (json.JSONDecodeError, ValueError):
        repaired = None
    if repaired is not None:
        problems = validate_structured(repaired, schema)
        if not problems:
            return {"value": repaired, "level": "json_repair", "problems": level1_problems}

    # L3 fallback -> low confidence, 转人工
    raise LowConfidenceParse(
        f"structured parse failed after raw_parse/json_repair: {level1_problems}"
    )
