"""JWT auth + RBAC (FR-20, PRD 9.1 Phase 3).

- token 格式: HS256, payload {sub, tenant_id, role, exp, iat}
- dev/test: `X-User-Id` + `X-Tenant-Id` 便捷头自动签发等效身份（不破坏 Phase 0 测试）
- prod: 必须携带 Authorization: Bearer <jwt>；X-Tenant-Id 被拒绝（FR-50）
"""
from __future__ import annotations

import os
import secrets

import jwt as pyjwt
from fastapi import Header, HTTPException

from runtime import config

# demo 密钥：环境变量优先；dev/test 随机生成也行，但为让测试与进程内多线程一致，固定派生
_JWT_SECRET = os.environ.get("JWT_SECRET", "agent-runtime-demo-secret-not-for-prod")
JWT_ALG = "HS256"
JWT_TTL_S = 3600


def issue_token(user_id: str, tenant_id: str, role: str, ttl_s: int = JWT_TTL_S) -> str:
    import time

    now = int(time.time())
    payload = {"sub": user_id, "tenant_id": tenant_id, "role": role, "iat": now, "exp": now + ttl_s}
    return pyjwt.encode(payload, _JWT_SECRET, algorithm=JWT_ALG)


def decode_token(token: str) -> dict:
    try:
        return pyjwt.decode(token, _JWT_SECRET, algorithms=[JWT_ALG])
    except pyjwt.ExpiredSignatureError:
        raise HTTPException(401, "UNAUTHORIZED: token expired") from None
    except pyjwt.InvalidTokenError:
        raise HTTPException(401, "UNAUTHORIZED: invalid token") from None


class Identity:
    __slots__ = ("user_id", "tenant_id", "role")

    def __init__(self, user_id: str, tenant_id: str, role: str):
        self.user_id = user_id
        self.tenant_id = tenant_id
        self.role = role


def get_identity(
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
    x_tenant_id: str | None = Header(default=None),
) -> Identity:
    """统一身份解析：JWT 优先；dev/test 允许便捷头。便捷头查库校验用户。"""
    if authorization:
        scheme, _, token = authorization.partition(" ")
        if scheme.lower() != "bearer" or not token:
            raise HTTPException(401, "UNAUTHORIZED: expected Bearer token")
        claims = decode_token(token)
        return Identity(user_id=claims["sub"], tenant_id=claims["tenant_id"], role=claims["role"])

    if config.APP_ENV in ("dev", "test"):
        if not x_user_id:
            raise HTTPException(401, "UNAUTHORIZED: missing identity (X-User-Id or Bearer)")
        if not x_tenant_id:
            raise HTTPException(401, "UNAUTHORIZED: missing X-Tenant-Id")
        identity = _resolve_dev_identity(x_user_id, x_tenant_id)
        return identity
    raise HTTPException(401, "UNAUTHORIZED")


def _resolve_dev_identity(user_id: str, tenant_id: str) -> Identity:
    """dev/test 便捷头：查库校验 user 存在且 tenant 匹配，role 以库为准。"""
    from runtime.db import SessionLocal
    from runtime.models import User

    with SessionLocal() as session:
        user = session.get(User, user_id)
        if user is None or user.tenant_id != tenant_id:
            raise HTTPException(403, "FORBIDDEN_ROLE: unknown user for tenant")
        return Identity(user_id=user.id, tenant_id=user.tenant_id, role=user.role)
