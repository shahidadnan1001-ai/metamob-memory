"""Provider-neutral LLM interface (the LLD's "Internal LLM Gateway").

Every reasoning step in the system (intent classifier, answer generator, meeting-note
extractor, conflict judge) calls ONLY these two functions:
- complete_json(system, user, schema) -> dict   structured output validated by the provider
- complete_text(system, user) -> str            grounded prose

The vendor is behind an adapter (app/llm_providers/, Adapter pattern) chosen by LLM_PROVIDER.
Only the Anthropic (Claude) adapter is implemented; others plug in by subclassing LLMProvider
and registering it. Nothing outside that package imports a vendor SDK, and access control
never depends on the model (Postgres RLS + the deterministic policy gate enforce it).
"""
from __future__ import annotations

import json

from app.config import settings


class LLMError(Exception):
    """status_code: the provider's HTTP status (None for connection errors/timeouts/bad output).
    billing: the account is out of credit / over its spend limit (fixable by an admin, so retryable)."""

    def __init__(self, message: str = "", *, status_code: int | None = None, billing: bool = False) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.billing = billing


class LLMRefusal(LLMError):
    pass


class LLMUnavailable(LLMError):
    pass


def provider_name() -> str:
    return settings.llm_provider


def llm_available() -> bool:
    return bool(settings.llm_api_key) and bool(settings.llm_model)


def _provider():
    from app.llm_providers import get_provider  # local import: providers import this module's errors

    if not settings.llm_api_key:
        raise LLMUnavailable(f"LLM not configured: set the API key for LLM_PROVIDER={settings.llm_provider}")
    if not settings.llm_model:
        raise LLMUnavailable(f"LLM not configured: set LLM_MODEL for LLM_PROVIDER={settings.llm_provider}")
    return get_provider(settings.llm_provider)


async def complete_json(system: str, user: str, schema: dict, *, effort: str = "low", max_tokens: int = 4000) -> dict:
    """`schema` must be a JSON schema object with additionalProperties: false and every property required
    (the strictest common denominator across providers)."""
    text = await _provider().generate(system, user, schema=schema, effort=effort, max_tokens=max_tokens)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise LLMError(f"LLM returned invalid JSON: {e}") from e


async def complete_text(system: str, user: str, *, effort: str = "medium", max_tokens: int = 8000) -> str:
    return await _provider().generate(system, user, schema=None, effort=effort, max_tokens=max_tokens)
