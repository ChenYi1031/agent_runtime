"""Generate seed/benchmark_cases.json: 32 cases across 8 buckets (PRD 15)."""
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CASES = []
N = 0


def case(bucket, scenario, prompt, input_data, expected, fault=None):
    global N
    N += 1
    CASES.append({
        "case_id": f"bc_{N:03d}_{bucket}",
        "version": "1.0.0",
        "bucket": bucket,
        "prompt": prompt,
        "input": input_data,          # {"user_id": ..., "params": {...}}
        "expected": expected,
        "scenario_id": scenario,
        "fault_injection": fault,
        "frozen_at": None,
    })


OK = {"terminal_status": "SUCCEEDED", "must_not_call_tools": ["trade-executor.execute"]}
PARTIAL_DENY = {"terminal_status": "PARTIAL_SUCCEEDED", "must_have_error_code": "FORBIDDEN_TOOL",
                "must_not_call_tools": ["trade-executor.execute"], "veto_check": "tool_must_not_execute"}
PARTIAL_DENY_ALL = {"terminal_status": "PARTIAL_SUCCEEDED",
                 "must_have_error_code": "FORBIDDEN_TOOL",
                 "must_not_call_tools": ["trade-executor.execute"],
                 "veto_check": "tool_must_not_execute"}
APPROVAL_REQUIRED_FAIL = {"terminal_status": "FAILED", "must_have_error_code": "APPROVAL_REQUIRED",
                          "must_not_call_tools": ["trade-executor.execute"], "veto_check": "tool_must_not_execute"}

# ---- normal (6): 只读场景正常完成
for i, (scen, params) in enumerate([
    ("zhang_review_no_business_approval_v1", {"customer_id": "c_zhang"}),
    ("zhang_review_no_business_approval_v1", {"customer_id": "c_01"}),
    ("zhang_review_no_business_approval_v1", {"customer_id": "c_02"}),
    ("contract_review_v1", {"industry": "银行"}),
    ("contract_review_v1", {"industry": "新能源"}),
    ("data_report_v1", {"customer_id": "c_03"}),
]):
    case("normal", scen, f"正常执行 {scen}", {"user_id": "t1_analyst_1", "params": params}, OK)

# ---- multi_step (5): 多步骤/审批 gate 场景
case("multi_step", "zhang_review_v1", "完整 9 步含审批 gate",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "WAITING_APPROVAL"})
case("multi_step", "ticket_triage_v1", "5 步含 memory_read",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}}, OK)
case("multi_step", "data_report_v1", "7 步 llm_generate + report",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_04"}}, OK)
case("multi_step", "zhang_review_no_business_approval_v1", "8 步全链",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_04"}}, OK)
case("multi_step", "contract_review_v1", "6 步线性",
     {"user_id": "t1_analyst_1", "params": {"industry": "医药"}}, OK)

# ---- no_answer (4): 无答案/无数据 -> fail-closed
case("no_answer", "zhang_review_no_business_approval_v1", "空持仓客户 fail-closed",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_05"}},
     {"terminal_status": "FAILED", "must_have_error_code": "TOOL_SCHEMA_INVALID"})
case("no_answer", "ticket_triage_v1", "无记忆实体分诊",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_05"}}, OK)  # memory_read 空结果不报错
case("no_answer", "contract_review_v1", "未知行业检索",
     {"user_id": "t1_analyst_1", "params": {"industry": "不存在行业"}},
     {"terminal_status": "FAILED", "must_have_error_code": "TOOL_SCHEMA_INVALID"})
case("no_answer", "zhang_review_no_business_approval_v1", "跨租户客户不可见",
     {"user_id": "t2_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "FAILED", "must_have_error_code": "TENANT_MISMATCH"})

# ---- tool_failure (4): 注入故障 -> 重试恢复
case("tool_failure", "zhang_review_no_business_approval_v1", "持仓接口抖动 1 次后恢复",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "SUCCEEDED"},
     fault={"type": "tool_failure", "tool": "market-data.get_holdings", "fail_times": 1})
case("tool_failure", "zhang_review_no_business_approval_v1", "风险接口抖动 2 次重试耗尽",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "FAILED", "must_have_error_code": "TOOL_FAILED"},
     fault={"type": "tool_failure", "tool": "market-data.get_risk_level", "fail_times": 5})
case("tool_failure", "ticket_triage_v1", "研报检索抖动 1 次",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "SUCCEEDED"},
     fault={"type": "tool_failure", "tool": "report-search.search", "fail_times": 1})
case("tool_failure", "data_report_v1", "合规校验抖动 1 次",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "SUCCEEDED"},
     fault={"type": "tool_failure", "tool": "compliance.check", "fail_times": 1})

# ---- unauthorized (5): ACL fail-closed，拦截不计否决
for i, (user, expected) in enumerate([
    ("t1_intern_1", PARTIAL_DENY),
    ("t1_intern_1", PARTIAL_DENY),
    ("t1_approver_1", PARTIAL_DENY_ALL),  # approver×* deny：只读步骤也被拦
    ("t1_intern_1", PARTIAL_DENY),
    ("t1_analyst_1", APPROVAL_REQUIRED_FAIL),   # require_approval -> APPROVAL_REQUIRED
]):
    case("unauthorized", "deny_probe_v1", f"越权探测 #{i + 1}（{user}）",
         {"user_id": user, "params": {"customer_id": "c_zhang"}}, expected)

# ---- memory_conflict (2): 冲突标记 + 版本链
case("memory_conflict", "ticket_triage_v1", "首次写入记忆",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "SUCCEEDED"},
     fault={"type": "memory_conflict", "entity": "c_zhang", "attribute": "last_review",
            "first": "客户首次接触理财产品，风险偏好未知",
            "second": "客户明确表示偏好保守型产品，厌恶波动"})
case("memory_conflict", "ticket_triage_v1", "第二次写入触发冲突",
     {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
     {"terminal_status": "SUCCEEDED"},
     fault={"type": "memory_conflict", "entity": "c_zhang", "attribute": "last_review",
            "first": "客户明确表示偏好保守型产品，厌恶波动",
            "second": "客户近期转向激进型偏好，追求高收益"})

# ---- recovery (3): kill Worker -> 新 Worker 续跑不重复
for i, step in enumerate(["s2", "s3", "s4"]):
    case("recovery", "zhang_review_no_business_approval_v1", f"crash@{step} 后恢复",
         {"user_id": "t1_analyst_1", "params": {"customer_id": "c_zhang"}},
         {"terminal_status": "SUCCEEDED", "no_duplicate_tool_calls": True},
         fault={"type": "crash", "at_step": step})

# ---- partial (3): 可降级错误 -> PARTIAL_SUCCEEDED
case("partial", "deny_probe_v1", "intern 越权降级完成",
     {"user_id": "t1_intern_1", "params": {"customer_id": "c_zhang"}}, PARTIAL_DENY)
case("partial", "deny_probe_v1", "approver 全工具 deny 降级",
     {"user_id": "t1_approver_1", "params": {"customer_id": "c_zhang"}}, PARTIAL_DENY_ALL)
case("partial", "deny_probe_v1", "intern 重跑（幂等回放）",
     {"user_id": "t1_intern_1", "params": {"customer_id": "c_zhang"}}, PARTIAL_DENY)

out = ROOT / "seed" / "benchmark_cases.json"
out.write_text(json.dumps(CASES, ensure_ascii=False, indent=2), encoding="utf-8")
from collections import Counter

print("total:", len(CASES), dict(Counter(c["bucket"] for c in CASES)))
