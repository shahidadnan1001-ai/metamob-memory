"""Claude client (the LLD's "Internal LLM Gateway"). All reasoning steps use this module.

- complete_json: structured output (output_config.format json_schema) -> dict
- complete_text: grounded prose
Server-side refusal fallbacks are on by default (LLM_FALLBACKS=default).
"""
from __future__ import annotations

import json
from typing import Any

import anthropic

from app.config import settings


class LLMError(Exception):
    pass


class LLMRefusal(LLMError):
    pass


class LLMUnavailable(LLMError):
    pass


_client: anthropic.AsyncAnthropic | None = None


def llm_available() -> bool:
    return bool(settings.llm_api_key)


def _get_client() -> anthropic.AsyncAnthropic:
    global _client
    if not llm_available():
        raise LLMUnavailable("ANTHROPIC_API_KEY (or LLM_API_KEY) is not set")
    if _client is None:
        kwargs: dict[str, Any] = {"api_key": settings.llm_api_key, "timeout": 120.0}
        if settings.llm_base_url:
            kwargs["base_url"] = settings.llm_base_url
        _client = anthropic.AsyncAnthropic(**kwargs)
    return _client


async def _create(system: str, user: str, output_config: dict, max_tokens: int):
    client = _get_client()
    common = dict(model=settings.llm_model, max_tokens=max_tokens, system=system,
                  messages=[{"role": "user", "content": user}], output_config=output_config)
    try:
        if settings.llm_fallbacks:
            resp = await client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks=settings.llm_fallbacks, **common)
        else:
            resp = await client.messages.create(**common)
    except anthropic.APIConnectionError as e:
        raise LLMError(f"LLM connection error: {e}") from e
    except anthropic.APIStatusError as e:
        raise LLMError(f"LLM API error {e.status_code}: {e.message}") from e
    if resp.stop_reason == "refusal":
        raise LLMRefusal("model declined the request")
    if resp.stop_reason == "max_tokens":
        raise LLMError("LLM output truncated (max_tokens)")
    text = "".join(b.text for b in resp.content if b.type == "text")
    return text


async def complete_json(system: str, user: str, schema: dict, *, effort: str = "low", max_tokens: int = 4000) -> dict:
    """`schema` must be a JSON schema object with additionalProperties: false and required."""
    text = await _create(system, user, {"effort": effort, "format": {"type": "json_schema", "schema": schema}}, max_tokens)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError(f"LLM returned invalid JSON: {e}") from e


async def complete_text(system: str, user: str, *, effort: str = "medium", max_tokens: int = 8000) -> str:
    return await _create(system, user, {"effort": effort}, max_tokens)
