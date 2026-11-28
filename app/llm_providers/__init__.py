"""LLM provider adapters (Adapter pattern).

The rest of the system depends only on app.llm (complete_json / complete_text). That facade
delegates to ONE adapter chosen by LLM_PROVIDER. Each adapter wraps a vendor SDK behind the same
`LLMProvider.generate()` contract, so swapping vendors never touches the read path, write path,
access control or prompts' callers.

Implemented: anthropic (Claude).

Adding a provider (e.g. OpenAI or Gemini) later:
  1. Create app/llm_providers/<name>_provider.py with a subclass of LLMProvider:
       - name = "<name>"
       - __init__: build the vendor client from settings.llm_api_key / settings.llm_base_url
       - generate(): when `schema` is given, use the vendor's strict JSON-schema output mode and
         return the JSON text; map vendor errors to LLMError, safety blocks to LLMRefusal and
         truncation to LLMError. Return plain text otherwise.
  2. Register it in _REGISTRY below (module path + class name). The SDK is imported lazily, so
     it is only needed when that provider is selected.
  3. Add its conventional API-key variable to PROVIDER_KEY_ENV in app/config.py.
  4. Set LLM_PROVIDER=<name> and LLM_MODEL=<model id>, then run scripts/test.sh: the provider
     is accepted only when the permission and quality evals pass on it.
"""
from __future__ import annotations

import importlib
from abc import ABC, abstractmethod


class LLMProvider(ABC):
    """Contract every adapter implements. Raise only app.llm errors (LLMError, LLMRefusal)."""

    name: str

    @abstractmethod
    async def generate(self, system: str, user: str, *, schema: dict | None, effort: str, max_tokens: int) -> str:
        """Return the model's text; a JSON document when `schema` (strict JSON Schema) is given.
        `effort` (low|medium|high|xhigh|max) is a hint; adapters without an equivalent ignore it."""


# provider name -> (module, class). Add new adapters here.
_REGISTRY: dict[str, tuple[str, str]] = {
    "anthropic": ("app.llm_providers.anthropic_provider", "AnthropicProvider"),
}

_instances: dict[str, LLMProvider] = {}


def registered_providers() -> list[str]:
    return sorted(_REGISTRY)


def get_provider(name: str) -> LLMProvider:
    if name not in _instances:
        if name not in _REGISTRY:
            from app.llm import LLMUnavailable

            raise LLMUnavailable(
                f"LLM_PROVIDER '{name}' has no adapter; available: {', '.join(registered_providers())}")
        module, cls = _REGISTRY[name]
        _instances[name] = getattr(importlib.import_module(module), cls)()
    return _instances[name]
