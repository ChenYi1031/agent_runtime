"""LLM gateway: Anthropic-compatible Messages API via httpx (Phase 1b).

- provider "mock": deterministic offline generation (tests / no-key env)
- provider "real": POST {base_url}/v1/messages with Bearer auth
- usage (input/output tokens) is returned so the executor can enforce the
  loop budget (FR-10) and emit model_fallback events (FR-13).
"""
from __future__ import annotations

import logging

import httpx

from runtime import config

log = logging.getLogger("llm")


class LLMError(Exception):
    pass


def _extract_text(data: dict) -> str:
    parts = [
        block.get("text", "")
        for block in data.get("content", [])
        if isinstance(block, dict) and block.get("type") == "text"
    ]
    return "".join(parts)


def call_llm(system: str, user_prompt: str, *, max_tokens: int | None = None,
             model: str | None = None) -> dict:
    """Return {"text", "usage": {"input_tokens", "output_tokens"}, "model"}."""
    if config.LLM_PROVIDER == "mock":
        return {
            "text": "",  # mock provider delegates to scenario generator upstream
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "model": "mock-v1",
        }

    url = config.LLM_BASE_URL.rstrip("/") + "/v1/messages"
    headers = {
        "Authorization": f"Bearer {config.LLM_API_KEY}",
        "anthropic-version": "2023-06-01",
        "Content-Type": "application/json",
    }
    payload = {
        "model": model or config.LLM_MODEL,
        "max_tokens": max_tokens or config.LLM_MAX_TOKENS,
        "system": system,
        "messages": [{"role": "user", "content": user_prompt}],
    }
    if config.LLM_THINKING == "disabled":
        payload["thinking"] = {"type": "disabled"}
    try:
        resp = httpx.post(url, headers=headers, json=payload, timeout=config.LLM_TIMEOUT_S)
    except httpx.HTTPError as exc:
        raise LLMError(f"llm request failed: {exc}") from None
    if resp.status_code != 200:
        raise LLMError(f"llm returned {resp.status_code}: {resp.text[:300]}")
    data = resp.json()
    usage = data.get("usage") or {}
    text = _extract_text(data)
    if not text.strip():
        # thinking 模型可能把 max_tokens 全部消耗在思考上（stop_reason=max_tokens），
        # text 为空 -> 视为可降级失败，由调用方走 mock 降级 (FR-13)
        raise LLMError(
            f"llm returned empty text (stop_reason={data.get('stop_reason')}); "
            "consider raising LLM_MAX_TOKENS"
        )
    return {
        "text": text,
        "usage": {
            "input_tokens": int(usage.get("input_tokens", 0)),
            "output_tokens": int(usage.get("output_tokens", 0)),
        },
        "model": data.get("model", payload["model"]),
    }
