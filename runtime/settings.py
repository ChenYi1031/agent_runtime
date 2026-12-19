"""运行时设置（Phase 7 settings UI）：DB app_setting 覆盖 .env 默认值，保存即热更新。

可管理键（LLM_SETUP_KEYS）：provider/base_url/api_key/model/max_tokens/timeout/thinking。
读取优先级：app_setting 行 > runtime.config（.env import 时加载）。
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from runtime import config
from runtime.models import AppSetting, utcnow

# key -> config 模块属性名
LLM_SETUP_KEYS: dict[str, str] = {
    "provider": "LLM_PROVIDER",
    "base_url": "LLM_BASE_URL",
    "api_key": "LLM_API_KEY",
    "model": "LLM_MODEL",
    "max_tokens": "LLM_MAX_TOKENS",
    "timeout_s": "LLM_TIMEOUT_S",
    "thinking": "LLM_THINKING",
    "embedding_dim": "EMBEDDING_DIM",
}


def _coerce(key: str, value):
    """按 config 现值类型转换（int/float/str）。"""
    current = getattr(config, LLM_SETUP_KEYS[key])
    if isinstance(current, bool):
        return bool(value)
    if isinstance(current, int):
        return int(value)
    if isinstance(current, float):
        return float(value)
    return str(value)


def get_overrides(session: Session) -> dict:
    rows = session.query(AppSetting).filter(AppSetting.key.in_(LLM_SETUP_KEYS)).all()
    return {r.key: r.value for r in rows}


def apply_settings(session: Session) -> int:
    """把 DB 覆盖值热更新到 runtime.config；返回应用条数。"""
    n = 0
    for key, value in get_overrides(session).items():
        attr = LLM_SETUP_KEYS[key]
        try:
            setattr(config, attr, _coerce(key, value))
            n += 1
        except (TypeError, ValueError):
            pass
    return n


def set_settings(session: Session, updates: dict, updated_by: str | None) -> dict:
    """保存并热更新；返回实际生效的键。"""
    applied = {}
    for key, value in (updates or {}).items():
        if key not in LLM_SETUP_KEYS or value is None:
            continue
        coerced = _coerce(key, value)
        row = session.get(AppSetting, key)
        if row is None:
            session.add(AppSetting(key=key, value=coerced, updated_by=updated_by))
        else:
            row.value = coerced
            row.updated_by = updated_by
        setattr(config, LLM_SETUP_KEYS[key], coerced)
        applied[key] = coerced
    session.commit()
    return applied


def current_view(session: Session) -> dict:
    """GET 用：当前生效值 + 来源 + 打码 key。"""
    overrides = get_overrides(session)
    out = {}
    for key, attr in LLM_SETUP_KEYS.items():
        value = getattr(config, attr)
        source = "db" if key in overrides else "env"
        if key == "api_key":
            value_str = str(value) if value else ""
            masked = f"***{value_str[-4:]}" if len(value_str) > 8 else ("已设置" if value_str else "")
            out[key] = {"value": masked, "source": source, "set": bool(value_str)}
        else:
            out[key] = {"value": value, "source": source}
    return out


def test_llm_connection(base_url: str, api_key: str, model: str,
                        timeout_s: float = 30.0) -> dict:
    """连通性测试：真实请求一次（max_tokens 32，thinking disabled）。"""
    import httpx

    url = (base_url or config.LLM_BASE_URL).rstrip("/") + "/v1/messages"
    key = api_key or config.LLM_API_KEY
    model_name = model or config.LLM_MODEL
    headers = {"Authorization": f"Bearer {key}", "anthropic-version": "2023-06-01",
               "Content-Type": "application/json"}
    payload = {"model": model_name, "max_tokens": 32, "thinking": {"type": "disabled"},
               "messages": [{"role": "user", "content": "回复 OK 两个字母即可"}]}
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=timeout_s)
    except httpx.HTTPError as exc:
        return {"ok": False, "error": f"request failed: {exc}"}
    if resp.status_code != 200:
        return {"ok": False, "error": f"HTTP {resp.status_code}: {resp.text[:200]}"}
    data = resp.json()
    text = "".join(b.get("text", "") for b in data.get("content", [])
                   if isinstance(b, dict) and b.get("type") == "text")
    return {"ok": True, "model": data.get("model"), "reply": text[:60],
            "usage": data.get("usage")}
