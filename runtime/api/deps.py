"""Request dependencies: identity + tenant context (FR-50 / FR-20).

Phase 3: get_identity 是权威依赖（JWT 优先，dev/test 便捷头）。
get_tenant 仅保留给 Phase 0 兼容路径（catalog 等只读端点）。
"""
from fastapi import Header, HTTPException

from runtime import config
from runtime.api.auth import Identity, get_identity  # noqa: F401  (re-export)


def get_tenant(x_tenant_id: str | None = Header(default=None)) -> str:
    """X-Tenant-Id header, dev/test only (FR-50). Phase 0 兼容路径。"""
    if config.APP_ENV in ("dev", "test"):
        return x_tenant_id or config.DEFAULT_TENANT_ID
    if x_tenant_id is not None:
        raise HTTPException(status_code=403, detail="TENANT_HEADER_FORBIDDEN_IN_PROD")
    return config.DEFAULT_TENANT_ID
