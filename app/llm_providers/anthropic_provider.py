"""Claude via the Anthropic SDK: structured outputs (output_config.format), effort control and
server-side refusal fallbacks (LLM_FALLBACKS=default)."""
from __future__ import annotations

from typing import Any

from app.config import settings
from app.llm import LLMError, LLMRefusal
from app.llm_providers import LLMProvider


class AnthropicProvider(LLMProvider):
    name = "anthropic"

    def __init__(self) -> None:
        import anthropic

        self._sdk = anthropic
        kwargs: dict[str, Any] = {"api_key": settings.llm_api_key, "timeout": 120.0}
        if settings.llm_base_url:
            kwargs["base_url"] = settings.llm_base_url
        self._client = anthropic.AsyncAnthropic(**kwargs)

    async def generate(self, system: str, user: str, *, schema: dict | None, effort: str, max_tokens: int) -> str:
        output_config: dict[str, Any] = {"effort": effort}
        if schema is not None:
            output_config["format"] = {"type": "json_schema", "schema": schema}
        common = dict(model=settings.llm_model, max_tokens=max_tokens, system=system,
                      messages=[{"role": "user", "content": user}], output_config=output_config)
        try:
            if settings.llm_fallbacks:
                resp = await self._client.beta.messages.create(
                    betas=["server-side-fallback-2026-07-01"], fallbacks=settings.llm_fallbacks, **common)
            else:
                resp = await self._client.messages.create(**common)
        except self._sdk.APIConnectionError as e:
            raise LLMError(f"LLM connection error: {e}") from e
        except self._sdk.APIStatusError as e:
            billing = "credit balance" in str(e.message).lower() or e.status_code == 402
            raise LLMError(f"LLM API error {e.status_code}: {e.message}", status_code=e.status_code,
                           billing=billing) from e
        if resp.stop_reason == "refusal":
            raise LLMRefusal("model declined the request")
        if resp.stop_reason == "max_tokens":
            raise LLMError("LLM output truncated (max_tokens)")
        return "".join(b.text for b in resp.content if b.type == "text")
