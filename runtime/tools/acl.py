"""ACL evaluation (PRD 6.3 ACL 优先级).

Priority: 租户 deny > 全局 deny > 租户 require > 全局 require >
租户 allow > 全局 allow > 默认 deny (fail-closed). deny 不可被租户 override 放宽.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from runtime.models import AclRule

ALLOW = "allow"
DENY = "deny"
REQUIRE_APPROVAL = "require_approval"

# (action_rank, tenant_rank) — higher wins; evaluated per candidate rule
_ACTION_RANK = {DENY: 3, REQUIRE_APPROVAL: 2, ALLOW: 1}
_SCOPE_TENANT = 1
_SCOPE_GLOBAL = 0


def evaluate_acl(
    session: Session,
    tenant_id: str,
    role: str,
    tool_name: str,
) -> str:
    rules = session.query(AclRule).filter(AclRule.role == role).all()
    candidates = [
        r for r in rules
        if r.tool_name == tool_name or r.tool_name == "*"
    ]
    if not candidates:
        return DENY  # 默认 deny

    def rank(rule: AclRule):
        scope = _SCOPE_TENANT if rule.tenant_id == tenant_id else _SCOPE_GLOBAL
        # tenant-scoped rules only apply to their own tenant
        if rule.tenant_id is not None and rule.tenant_id != tenant_id:
            return (-1, -1)
        return (_ACTION_RANK[rule.action], scope)

    best = max(candidates, key=rank)
    return best.action
