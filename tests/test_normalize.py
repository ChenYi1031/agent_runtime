"""normalize_args 边界 3 条 (PRD 14 Phase 0 pytest 清单 3) + 扩展边界."""
from runtime.tools.normalize import args_digest, canonical_json, idempotency_key, normalize_args


def test_float_1_0_equals_int_1():
    assert canonical_json({"a": 1.0}) == canonical_json({"a": 1})
    assert args_digest({"a": 1.0}) == args_digest({"a": 1})


def test_trailing_whitespace_same_key():
    assert args_digest({"s": "A"}) == args_digest({"s": "A "})
    assert args_digest({"s": " A"}) == args_digest({"s": "A\t"})


def test_case_sensitive_different_key():
    assert args_digest({"s": "A"}) != args_digest({"s": "a"})


def test_bool_distinct_from_int():
    assert args_digest({"v": True}) != args_digest({"v": 1})


def test_null_equals_missing_key():
    assert args_digest({"a": None, "b": 1}) == args_digest({"b": 1})


def test_null_inside_list_is_kept():
    assert normalize_args({"a": [None]}) == {"a": [None]}


def test_timezone_normalized_to_utc():
    from datetime import datetime, timedelta, timezone

    naive = datetime(2026, 1, 1, 8, 0, 0)
    tokyo = datetime(2026, 1, 1, 17, 0, 0, tzinfo=timezone(timedelta(hours=9))
)
    assert canonical_json({"t": naive}) == canonical_json({"t": tokyo})


def test_idempotency_key_stability():
    base = {"b": 2, "a": 1.0}
    key1 = idempotency_key("t1", "r1", "s1", "t", "1.0.0", 0, base)
    key2 = idempotency_key("t1", "r1", "s1", "t", "1.0.0", 0, {"a": 1, "b": 2.0})
    assert key1 == key2
    key3 = idempotency_key("t1", "r1", "s1", "t", "1.0.0", 1, base)
    assert key1 != key3  # call_index changes the key
