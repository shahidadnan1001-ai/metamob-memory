"""Adapter pattern for LLM providers: the facade (app.llm) delegates to whichever adapter is
registered for LLM_PROVIDER, so a new vendor plugs in without touching any caller. No network."""
from __future__ import annotations

import pytest

import app.llm as llm
import app.llm_providers as providers
from app.llm_providers import LLMProvider, get_provider, registered_providers


class FakeProvider(LLMProvider):
    name = "fake"
    calls: list[dict] = []

    async def generate(self, system, user, *, schema, effort, max_tokens):
        FakeProvider.calls.append({"schema": schema, "effort": effort})
        return '{"ok": true}' if schema is not None else "plain answer"


@pytest.fixture
def fake_registered(monkeypatch):
    monkeypatch.setitem(providers._REGISTRY, "fake", (__name__, "FakeProvider"))
    monkeypatch.setattr(providers, "_instances", {})
    FakeProvider.calls = []
    return FakeProvider


def test_anthropic_is_the_registered_default():
    assert "anthropic" in registered_providers()
    assert get_provider("anthropic").name == "anthropic"
    assert isinstance(get_provider("anthropic"), LLMProvider)


def test_unknown_provider_is_a_clear_error():
    with pytest.raises(llm.LLMUnavailable, match="no adapter"):
        get_provider("does-not-exist")


def test_adapter_contract_is_enforced():
    class Incomplete(LLMProvider):
        name = "incomplete"

    with pytest.raises(TypeError):
        Incomplete()  # generate() is abstract


async def test_facade_delegates_to_selected_adapter(fake_registered, monkeypatch):
    # Swap the provider: the same complete_json / complete_text callers now hit the fake adapter.
    monkeypatch.setattr(llm, "_provider", lambda: get_provider("fake"))
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
              "additionalProperties": False}
    assert await llm.complete_json("sys", "user", schema, effort="low") == {"ok": True}
    assert await llm.complete_text("sys", "user") == "plain answer"
    assert fake_registered.calls[0] == {"schema": schema, "effort": "low"}
    assert fake_registered.calls[1]["schema"] is None


async def test_facade_rejects_non_json_from_adapter(fake_registered, monkeypatch):
    class Broken(FakeProvider):
        async def generate(self, *a, **k):
            return "not json"

    monkeypatch.setattr(llm, "_provider", lambda: Broken())
    with pytest.raises(llm.LLMError, match="invalid JSON"):
        await llm.complete_json("s", "u", {"type": "object"})
