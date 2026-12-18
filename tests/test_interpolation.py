"""变量插值边界 (PRD 5.4): fail-closed / 数组下标 / 类型保持 / 不传 None."""
import pytest

from runtime.orchestrator.executor import UnresolvedVariable, interpolate


CTX = {
    "input": {"customer_id": "c_zhang", "limit": 3},
    "steps": {"s1": {"output": {"reports": [{"report_id": "r001"}, {"report_id": "r002"}],
                                     "top_industry": "银行"}}},
}


def test_unresolved_variable_fails_closed():
    with pytest.raises(UnresolvedVariable):
        interpolate({"x": "{{input.missing}}"}, CTX)


def test_null_reference_fails_closed_not_none():
    ctx = {"input": {"customer_id": None}, "steps": {}}
    with pytest.raises(UnresolvedVariable):
        interpolate({"x": "{{input.customer_id}}"}, ctx)


def test_whole_value_keeps_type():
    assert interpolate({"n": "{{input.limit}}"}, CTX) == {"n": 3}
    assert interpolate({"n": "{{input.limit}}"}, CTX)["n"] == 3
    assert isinstance(interpolate({"n": "{{input.limit}}"}, CTX)["n"], int)


def test_embedded_variable_stringified():
    assert interpolate({"msg": "客户 {{input.customer_id}} 复盘"}, CTX) == {"msg": "客户 c_zhang 复盘"}


def test_array_index_resolution():
    out = interpolate({"rid": "{{steps.s1.output.reports[0].report_id}}"}, CTX)
    assert out == {"rid": "r001"}
    out2 = interpolate({"rid": "{{steps.s1.output.reports[1].report_id}}"}, CTX)
    assert out2 == {"rid": "r002"}


def test_array_index_out_of_range_fails_closed():
    with pytest.raises(UnresolvedVariable):
        interpolate({"rid": "{{steps.s1.output.reports[9].report_id}}"}, CTX)


def test_memory_prefix_not_supported_yet():
    # Phase 4 才有记忆；Phase 1a 必须 fail-closed 而不是静默传 None
    with pytest.raises(UnresolvedVariable):
        interpolate({"m": "{{memory.risk_preference}}"}, CTX)


def test_range_syntax_not_supported():
    # PRD 5.4: 不支持 s1..s4 范围语法 -> 按 fail-closed 处理
    with pytest.raises(UnresolvedVariable):
        interpolate({"x": "{{steps.s1..s4.output}}"}, CTX)
