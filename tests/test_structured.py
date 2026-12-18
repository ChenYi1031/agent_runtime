"""结构化输出三级解析降级 (FR-12): raw_parse -> json_repair -> fallback."""
import pytest

from runtime.tools.structured import LowConfidenceParse, parse_structured, validate_structured

SCHEMA = {"type": "object", "required": ["ticket_type"],
          "properties": {"ticket_type": {"type": "string"}, "priority": {"type": "string"}}}


def test_l1_dict_passthrough():
    out = parse_structured({"ticket_type": "a", "priority": "high"}, SCHEMA)
    assert out["level"] == "raw_parse"
    assert out["value"]["ticket_type"] == "a"


def test_l1_json_string():
    out = parse_structured('{"ticket_type": "a", "priority": "high"}', SCHEMA)
    assert out["level"] == "raw_parse"


def test_l2_markdown_fence_repaired():
    raw = '好的，结果如下：\n```json\n{"ticket_type": "a", "priority": "high",}\n```'
    out = parse_structured(raw, SCHEMA)
    assert out["level"] == "json_repair"
    assert out["value"]["priority"] == "high"


def test_l2_single_quotes_and_noise():
    raw = "模型输出：{'ticket_type': 'a', 'priority': 'high'} 以上。"
    out = parse_structured(raw, SCHEMA)
    assert out["level"] == "json_repair"


def test_l3_low_confidence_raises():
    with pytest.raises(LowConfidenceParse):
        parse_structured("这不是结构化输出", SCHEMA)


def test_schema_missing_required():
    problems = validate_structured({"priority": "high"}, SCHEMA)
    assert any("ticket_type" in p for p in problems)


def test_schema_type_mismatch():
    problems = validate_structured({"ticket_type": 123}, SCHEMA)
    assert any("ticket_type" in p for p in problems)


def test_schema_bool_not_integer():
    problems = validate_structured({"ticket_type": "a", "priority": "high", "n": True},
                                   {"type": "object", "properties": {"n": {"type": "integer"}}})
    assert any("n" in p for p in problems)
