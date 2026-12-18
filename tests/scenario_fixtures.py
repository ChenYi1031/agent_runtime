"""Test-only scenario templates shared by conftest and ad-hoc debug scripts."""
DENY_PROBE_DEFINITION = {
    "scenario_id": "deny_probe_v1",
    "version": "1.0.0",
    "name": "deny probe",
    "domain": "test",
    "input_schema": {"type": "object", "required": ["customer_id"],
                     "properties": {"customer_id": {"type": "string"}}},
    "steps": [
        {"step_id": "s1", "name": "holdings", "type": "tool_call",
         "tool": "market-data.get_holdings",
         "params": {"customer_id": "{{input.customer_id}}"},
         "requires_approval": False, "side_effect": "read",
         "depends_on": [], "mandatory": True},
        {"step_id": "s2", "name": "try write", "type": "tool_call",
         "tool": "trade-executor.execute",
         "params": {"customer_id": "{{input.customer_id}}", "suggestions": [], "order_ref": "T1"},
         "requires_approval": False, "side_effect": "external_write",
         "depends_on": ["s1"], "mandatory": True},
        {"step_id": "s3", "name": "audit", "type": "memory_write",
         "tool": "audit.write",
         "params": {"action": "probe", "resource": "{{input.customer_id}}", "result": "partial"},
         "requires_approval": False, "side_effect": "system_internal",
         "depends_on": ["s2"], "mandatory": True},
    ],
    "mandatory_steps": ["s1", "s2", "s3"],
    "required_gates": [],
    "allowed_tools": ["market-data.get_holdings", "trade-executor.execute", "audit.write"],
    "write_policy": {"system_internal": "allow", "business_internal": "require_approval",
                     "external_write": "deny"},
}


def insert_deny_probe(session) -> None:
    from runtime.models import ScenarioTemplate

    if not session.get(ScenarioTemplate, ("deny_probe_v1", "1.0.0")):
        d = DENY_PROBE_DEFINITION
        session.add(ScenarioTemplate(
            id=d["scenario_id"], version=d["version"], name=d["name"], domain=d["domain"],
            definition=d, mandatory_steps=d["mandatory_steps"], required_gates=[],
            allowed_tools=d["allowed_tools"], write_policy=d["write_policy"], frozen_at=None,
        ))
        session.commit()
