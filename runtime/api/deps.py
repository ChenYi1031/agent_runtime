"""Request dependencies: tenant context (FR-50)."""
from fastapi import Header, HTTPException

from runtime import config


def get_tenant(x_tenant_id: str | None = Header(default=None)) -> str:
    """X-Tenant-Id header, dev/test only (FR-50).

    dev/test: missing -> default t1; prod forbids the header entirely.
    """
    if config.APP_ENV in ("dev", "test"):
        return x_tenant_id or config.DEFAULT_TENANT_ID
    if x_tenant_id is not None:
        raise HTTPException(status_code=403, detail="TENANT_HEADER_FORBIDDEN_IN_PROD")
    return config.DEFAULT_TENANT_ID
