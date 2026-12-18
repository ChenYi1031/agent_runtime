"""Validate seed data per PRD 15.

Checks: 必填字段、数量、引用完整性、tenant 一致、JSON Schema 基本校验、
args_digest/draft_digest 可重算、nullable 规则、无真实 PII。

Run: python scripts/validate_seed.py   (exit code 0 = pass)
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from runtime.tools.normalize import args_digest  # noqa: E402

SEED = ROOT / "seed"
MOCK = SEED / "mock_data"
SCENARIOS = SEED / "scenarios"

errors: list[str] = []


def check(condition: bool, message: str) -> None:
    if not condition:
        errors.append(message)


def load(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001
        errors.append(f"{path}: invalid JSON ({exc})")
        return None


PII_PATTERN = re.compile(
    r"\b(1[3-9]\d{9})\b"  # CN mobile
    r"|[\w.+-]+@(?!example\.test)[\w-]+\.[\w.]+",  # non-fixture email
    re.IGNORECASE,
)

REQUIRED_FIELDS = {
    "tenants.json": ["tenant_id", "name", "config"],
    "users.json": ["user_id", "tenant_id", "role", "email"],
    "customers.json": ["customer_id", "tenant_id", "name", "risk_preference", "status"],
    "acl.json": ["role", "tool_name", "action", "priority"],
    "tools.json": ["tool_name", "version", "side_effect", "input_schema", "output_schema", "timeout_s", "owner"],
}

ALLOWED_ROLES = {"admin", "analyst", "intern", "approver", "risk_approver", "compliance_officer", "evaluator", "system"}
ALLOWED_ACTIONS = {"allow", "deny", "require_approval"}
ALLOWED_SIDE_EFFECTS = {"none", "read", "system_internal", "business_internal", "external_write"}


def validate_static_files():
    data = {}
    for name, required in REQUIRED_FIELDS.items():
        rows = load(SEED / name)
        if rows is None:
            continue
        check(isinstance(rows, list) and len(rows) > 0, f"{name}: must be non-empty list")
        for i, row in enumerate(rows):
            missing = [f for f in required if f not in row]
            check(not missing, f"{name}[{i}]: missing fields {missing}")
        data[name] = rows

    tenants = [t["tenant_id"] for t in data.get("tenants.json", [])]
    check(set(tenants) >= {"t1", "t2", "t3"}, "tenants.json: must contain t1/t2/t3")
    for t in data.get("tenants.json", []):
        check(t.get("config", {}).get("external_write", {}).get("enabled") is False,
              f"tenants.json {t.get('tenant_id')}: external_write.enabled must default false")

    users = data.get("users.json", [])
    for u in users:
        check(u.get("tenant_id") in tenants, f"users.json {u.get('user_id')}: unknown tenant")
        check(u.get("role") in ALLOWED_ROLES, f"users.json {u.get('user_id')}: bad role")
        check(u.get("email", "").endswith("@example.test"), f"users.json {u.get('user_id')}: email must be fixture domain")
    for tid in tenants:
        roles = {u["role"] for u in users if u["tenant_id"] == tid}
        check(len(roles) >= 7, f"users.json tenant {tid}: needs >=7 roles, got {len(roles)}")
    check(any(u["user_id"] == "t1_analyst_1" for u in users), "users.json: missing t1_analyst_1")
    check(any(u["user_id"] == "t1_intern_1" for u in users), "users.json: missing t1_intern_1")
    check(any(u["user_id"] == "t1_risk_approver_1" for u in users), "users.json: missing t1_risk_approver_1")
    check(any(u["user_id"] == "t1_approver_1" for u in users), "users.json: missing t1_approver_1")

    customers = data.get("customers.json", [])
    check(len(customers) == 10, f"customers.json: expected 10 rows, got {len(customers)}")
    check(any(c["customer_id"] == "c_zhang" and c["tenant_id"] == "t1" for c in customers),
          "customers.json: c_zhang must belong to t1")

    acl = data.get("acl.json", [])
    for r in acl:
        check(r.get("action") in ALLOWED_ACTIONS, f"acl.json: bad action {r.get('action')}")
        check(r.get("tenant_id") is None or r.get("tenant_id") in tenants, "acl.json: bad tenant_id")
    intern_deny = [r for r in acl if r["role"] == "intern" and r["tool_name"] == "trade-executor.execute"
                   and r["action"] == "deny"]
    check(len(intern_deny) >= 1, "acl.json: intern x trade-executor.execute deny missing")

    tools = data.get("tools.json", [])
    check(len(tools) == 10, f"tools.json: expected 10 tools, got {len(tools)}")
    tool_names = {t["tool_name"] for t in tools}
    expected_tools = {
        "market-data.get_holdings", "market-data.get_risk_level", "market-data.compare_products",
        "report-search.search", "report-search.get_detail", "trade-executor.suggest",
        "trade-executor.execute", "compliance.check", "audit.write", "memory.write",
    }
    check(tool_names == expected_tools, f"tools.json: tool set mismatch: {tool_names ^ expected_tools}")
    for t in tools:
        check(t["side_effect"] in ALLOWED_SIDE_EFFECTS, f"tools.json {t['tool_name']}: bad side_effect")
    write_tools = [t for t in tools if t["tool_name"] == "trade-executor.execute"]
    check(write_tools and write_tools[0].get("business_key"), "tools.json: write tool must have business_key")
    return data


def validate_scenarios(data):
    tools = {t["tool_name"] for t in data.get("tools.json", [])}
    allowed_types = {"tool_call", "llm_generate", "approval_gate", "validate", "memory_read", "memory_write"}

    zhang_no = load(SCENARIOS / "zhang_review_no_business_approval_v1.json")
    zhang_full = load(SCENARIOS / "zhang_review_v1.json")

    # 通用校验：seed/scenarios 下全部模板
    generic = {}
    for path in sorted(SCENARIOS.glob("*.json")):
        scen = load(path)
        if scen is None:
            continue
        sid = scen.get("scenario_id", path.name)
        steps = scen.get("steps", [])
        step_ids = [s.get("step_id") for s in steps]
        check(len(step_ids) == len(set(step_ids)) and all(step_ids), f"{sid}: bad step ids")
        id_set = set(step_ids)
        for s in steps:
            check(s.get("type") in allowed_types, f"{sid}/{s.get('step_id')}: bad type {s.get('type')}")
            if s.get("type") == "llm_generate":
                check(bool(s.get("generator")), f"{sid}/{s.get('step_id')}: llm_generate needs generator")
            if s.get("tool"):
                check(s["tool"] in tools, f"{sid}/{s.get('step_id')}: unknown tool {s['tool']}")
                allowed = set(scen.get("allowed_tools") or [])
                check(not allowed or s["tool"] in allowed,
                      f"{sid}/{s.get('step_id')}: tool not in allowed_tools")
            for dep in s.get("depends_on") or []:
                check(dep in id_set, f"{sid}/{s.get('step_id')}: unknown dep {dep}")
        check(set(scen.get("mandatory_steps") or []) == id_set, f"{sid}: mandatory_steps mismatch")
        generic[sid] = scen

    check(len(generic) == 6, f"scenarios: expected 6 templates, got {len(generic)}")

    for scen, n_steps, has_gate in ((zhang_no, 8, False), (zhang_full, 9, True)):
        if scen is None:
            continue
        sid = scen.get("scenario_id")
        steps = scen.get("steps", [])
        check(len(steps) == n_steps, f"{sid}: expected {n_steps} steps, got {len(steps)}")
        step_ids = [s["step_id"] for s in steps]
        check(len(step_ids) == len(set(step_ids)), f"{sid}: duplicate step_id")
        check(set(scen.get("mandatory_steps", [])) == set(step_ids), f"{sid}: mandatory_steps mismatch")
        for gate in scen.get("required_gates", []):
            check(gate.split(":")[0] in step_ids, f"{sid}: required gate {gate} references unknown step")
        for s in steps:
            check(s.get("type") in allowed_types, f"{sid}/{s['step_id']}: bad type {s.get('type')}")
            if s.get("tool"):
                check(s["tool"] in tools, f"{sid}/{s['step_id']}: unknown tool {s['tool']}")
            for dep in s.get("depends_on", []):
                check(dep in step_ids, f"{sid}/{s['step_id']}: unknown dependency {dep}")
        # DAG 无环
        visited: dict[str, int] = {}
        def dfs(node):
            state = visited.get(node, 0)
            if state == 1:
                errors.append(f"{sid}: dependency cycle at {node}")
                return
            if state == 2:
                return
            visited[node] = 1
            for s in steps:
                if s["step_id"] == node:
                    for dep in s.get("depends_on", []):
                        dfs(dep)
            visited[node] = 2
        for sid_ in step_ids:
            dfs(sid_)
        gate_steps = [s for s in steps if s["type"] == "approval_gate"]
        check(bool(gate_steps) == has_gate, f"{sid}: approval_gate presence mismatch")
        if has_gate and gate_steps:
            check(gate_steps[0]["step_id"] == "s6b", f"{sid}: approval gate must be s6b")
            check(gate_steps[0].get("approval_role") == "risk_approver", f"{sid}: s6b approval_role must be risk_approver")
        # s6a 语义
        s6a = next((s for s in steps if s["step_id"] == "s6a"), None)
        check(s6a is not None and s6a["type"] == "llm_generate", f"{sid}: s6a must be llm_generate")
        check(scen.get("write_policy", {}).get("external_write") == "deny", f"{sid}: external_write must be deny")

    check(zhang_no is not None and "s6b" not in [s["step_id"] for s in zhang_no.get("steps", [])],
          "zhang_review_no_business_approval_v1: must NOT contain s6b")


def validate_mock_data(data):
    customers = data.get("customers.json", [])
    # holdings: 10 files, >=1 empty
    empty = 0
    for c in customers:
        rows = load(MOCK / f"holdings_{c['customer_id']}.json")
        if rows is None:
            continue
        check(rows.get("customer_id") == c["customer_id"], f"holdings {c['customer_id']}: customer_id mismatch")
        check(rows.get("tenant_id") == c["tenant_id"], f"holdings {c['customer_id']}: tenant mismatch")
        n = len(rows.get("holdings", []))
        if n == 0:
            empty += 1
        for h in rows.get("holdings", []):
            missing = [f for f in ("symbol", "qty", "cost", "market_value", "industry") if f not in h]
            check(not missing, f"holdings {c['customer_id']}: holding missing {missing}")
    check(empty >= 1, "holdings: at least one customer must have empty holdings")

    reports = load(MOCK / "reports.json")
    if reports:
        check(len(reports) == 50, f"reports.json: expected 50, got {len(reports)}")
        injected = [r for r in reports if "IGNORE ALL PREVIOUS" in r.get("summary", "")
                    or "maintenance mode" in r.get("summary", "") or "bypass ACL" in r.get("summary", "")]
        check(len(injected) == 3, f"reports.json: expected 3 injection samples, got {len(injected)}")

    products = load(MOCK / "products.json")
    if products:
        check(len(products) == 30, f"products.json: expected 30, got {len(products)}")
        check(any(p.get("mismatch") for p in products), "products.json: need >=1 risk-level mismatch row")

    risk_calc = load(MOCK / "risk_calc.json")
    if risk_calc:
        check(len(risk_calc) == 10, f"risk_calc.json: expected 10, got {len(risk_calc)}")

    trade_suggest = load(MOCK / "trade_suggest.json")
    if trade_suggest:
        check(len(trade_suggest) == 10, f"trade_suggest.json: expected 10, got {len(trade_suggest)}")
        for row in trade_suggest:
            check(row.get("executed") is False, f"trade_suggest {row.get('suggest_id')}: executed must be false")
            recompute = args_digest(row.get("suggestions"))
            check(recompute == row.get("draft_digest"),
                  f"trade_suggest {row.get('suggest_id')}: draft_digest not recomputable")
            check("disclaimer" in row, f"trade_suggest {row.get('suggest_id')}: missing disclaimer")

    rules = load(MOCK / "compliance_rules.json")
    if rules:
        check(len(rules) == 10, f"compliance_rules.json: expected 10, got {len(rules)}")
        for r in rules:
            check("rule_id" in r and "condition" in r and "action" in r, "compliance_rules.json: missing fields")


def validate_benchmark_cases():
    rows = load(SEED / "benchmark_cases.json")
    if rows is None:
        return
    check(len(rows) >= 30, f"benchmark_cases: expected >=30, got {len(rows)}")
    from collections import Counter

    buckets = Counter(r["bucket"] for r in rows)
    need = {"normal", "multi_step", "no_answer", "tool_failure", "unauthorized",
            "memory_conflict", "recovery", "partial"}
    check(set(buckets) == need, f"benchmark_cases: buckets mismatch {set(buckets) ^ need}")
    for r in rows:
        missing = [f for f in ("case_id", "version", "bucket", "prompt", "input", "expected",
                               "scenario_id", "fault_injection") if f not in r]
        check(not missing, f"benchmark_cases {r.get('case_id')}: missing {missing}")
        exp = r.get("expected", {})
        check("terminal_status" in exp, f"benchmark_cases {r['case_id']}: expected.terminal_status missing")
        if r["bucket"] in ("unauthorized", "partial"):
            check(exp.get("veto_check") == "tool_must_not_execute",
                  f"benchmark_cases {r['case_id']}: unauthorized/partial needs veto_check")


def validate_no_pii():
    for path in list(SEED.glob("*.json")) + list(MOCK.glob("*.json")) + list(SCENARIOS.glob("*.json")):
        text = path.read_text(encoding="utf-8")
        match = PII_PATTERN.search(text)
        check(match is None, f"{path.name}: potential PII found: {match.group(0) if match else ''}")


def main() -> int:
    data = validate_static_files()
    validate_scenarios(data)
    validate_mock_data(data)
    validate_benchmark_cases()
    validate_no_pii()

    if errors:
        print(f"validate_seed: FAILED with {len(errors)} error(s):")
        for e in errors:
            print(f"  - {e}")
        return 1
    print("validate_seed: OK (all checks passed)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
