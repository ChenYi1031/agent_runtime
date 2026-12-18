"""工具网关增强 (FR-16): 超时/重试语义、输出大小限制、故障注入."""
import pytest

from runtime.db import SessionLocal
from runtime.tools import gateway
from runtime.tools.gateway import ToolError, ToolForbidden, ToolOutputTooLarge


def _call(tool, args, role="analyst", tenant="t1", max_retries=0):
    with SessionLocal() as session:
        return gateway.call_tool(session, tenant_id=tenant, role=role,
                                 tool_name=tool, tool_args=args, max_retries=max_retries)


def setup_function():
    gateway.clear_faults()


def teardown_function():
    gateway.clear_faults()


def test_transient_failure_retries_then_succeeds():
    gateway.inject_failure("market-data.get_holdings", times=2)
    out = _call("market-data.get_holdings", {"customer_id": "c_zhang"}, max_retries=2)
    assert out["attempts"] == 3
    assert out["result"]["customer_id"] == "c_zhang"


def test_transient_failure_exhausts_retries():
    gateway.inject_failure("market-data.get_holdings", times=5)
    with pytest.raises(ToolError) as exc:
        _call("market-data.get_holdings", {"customer_id": "c_zhang"}, max_retries=2)
    assert exc.value.code == "TOOL_FAILED"


def test_forbidden_never_retries():
    gateway.inject_failure("trade-executor.execute", times=1)
    with pytest.raises(ToolForbidden):
        # intern deny：即使注册了故障注入，ACL deny 也不重试、立即抛出
        _call("trade-executor.execute", {"customer_id": "c_zhang", "suggestions": []},
              role="intern", max_retries=3)


def test_schema_invalid_no_retry():
    gateway.inject_failure("market-data.get_holdings", times=3)
    with pytest.raises(ToolError) as exc:
        _call("market-data.get_holdings", {"wrong_param": 1}, max_retries=3)
    assert exc.value.code == "TOOL_SCHEMA_INVALID"


def test_acl_decision_matrix():
    # analyst: allow；intern: deny；approver: deny（全局 approver×* deny）
    with SessionLocal() as session:
        from runtime.tools import acl as acl_mod

        assert acl_mod.evaluate_acl(session, "t1", "analyst", "market-data.get_holdings") == "allow"
        assert acl_mod.evaluate_acl(session, "t1", "intern", "trade-executor.execute") == "deny"
        assert acl_mod.evaluate_acl(session, "t1", "approver", "market-data.get_holdings") == "deny"
        # 未知角色默认 deny（fail-closed）
        assert acl_mod.evaluate_acl(session, "t1", "ghost_role", "market-data.get_holdings") == "deny"


def test_output_size_limit():
    from unittest import mock as ut_mock

    with SessionLocal() as session:
        with ut_mock.patch.object(gateway, "MAX_OUTPUT_BYTES", 10):
            with pytest.raises(ToolOutputTooLarge):
                gateway.call_tool(session, tenant_id="t1", role="analyst",
                                  tool_name="market-data.get_holdings",
                                  tool_args={"customer_id": "c_zhang"})
