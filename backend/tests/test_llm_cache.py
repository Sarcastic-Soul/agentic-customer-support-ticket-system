"""The Redis LLM cache: same inputs give the same key, any change gives a
new one, and a hit skips the provider. Pure: Redis and the model are faked.
"""

from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

import app.llm.registry as registry
from app.config import settings
from app.llm.cache import cache_active, cache_key
from app.llm.roles import LLMRole


def test_key_is_stable_and_sensitive_to_every_input():
    msgs = [SystemMessage(content="sys"), HumanMessage(content="where is ORD-10432")]
    base = cache_key("nebius", "m1", msgs)
    assert base == cache_key("nebius", "m1", list(msgs))
    assert base != cache_key("nebius", "m2", msgs)
    assert base != cache_key("gemini", "m1", msgs)
    assert base != cache_key("nebius", "m1", [msgs[0], HumanMessage(content="where is ORD-10433")])
    assert base != cache_key("nebius", "m1", "where is ORD-10432")


async def test_second_identical_call_is_served_from_cache(monkeypatch):
    store: dict[str, dict] = {}
    built = []

    async def fake_get(key):
        return store.get(key)

    async def fake_put(key, value):
        store[key] = value

    def fake_build(provider, model):
        built.append((provider, model))
        return GenericFakeChatModel(messages=iter([AIMessage(content="It ships tomorrow.")]))

    monkeypatch.setattr(settings, "llm_cache_enabled", False)
    assert not cache_active("nebius")
    monkeypatch.setattr(settings, "llm_cache_enabled", True)
    assert cache_active("nebius") and not cache_active("stub")
    monkeypatch.setattr(registry, "cache_get", fake_get)
    monkeypatch.setattr(registry, "cache_put", fake_put)
    monkeypatch.setattr(registry, "_build_model", fake_build)

    client = registry.LLMClient(LLMRole.reason)
    client._candidates = [("nebius", "fake-model")]

    first = await client.ainvoke("where is my order")
    second = await client.ainvoke("where is my order")

    assert first.text == second.text == "It ships tomorrow."
    assert first.cached is False
    assert second.cached is True
    assert len(built) == 1  # the provider was called once
