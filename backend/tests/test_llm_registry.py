"""Which model answers, and what happens when one fails or runs out of quota.
No real API is called."""

from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from app.llm.registry import (
    AllProvidersFailedError,
    LLMClient,
    _RateLimiter,
    _structured_options,
    _usable_candidates,
    parse_route,
)
from app.llm.roles import LLMRole


@pytest.fixture(autouse=True)
def _no_role_routes(monkeypatch):
    """The real .env may set ROUTE_<ROLE>, which replaces the default pair."""
    from app.llm.registry import settings

    for role in LLMRole:
        if hasattr(settings, f"route_{role.value}"):
            monkeypatch.setattr(settings, f"route_{role.value}", "")
    # Quota cooldowns are process-global; start every test with none.
    monkeypatch.setattr("app.llm.registry._cooldown_until", {})


class Classification(BaseModel):
    intent: str
    confidence: float


class FakeClock:
    """Controls time.monotonic() and stands in for asyncio.sleep() so rate
    limiter tests are instant and deterministic instead of actually waiting
    up to a minute per test.
    """

    def __init__(self, start: float = 1000.0) -> None:
        self.now = start
        self.sleep_calls: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleep_calls.append(seconds)
        self.now += seconds


def _patch_clock(monkeypatch) -> FakeClock:
    clock = FakeClock()
    monkeypatch.setattr("app.llm.registry.time.monotonic", clock.monotonic)
    monkeypatch.setattr("app.llm.registry.asyncio.sleep", clock.sleep)
    return clock


@pytest.fixture
def providers(monkeypatch):
    """Gemini first, Groq second. Set providers.fail[name] to break one;
    providers.calls lists who was asked, providers.paced who was slowed down."""

    class Providers:
        fail: dict[str, Exception] = {}
        calls: list[str] = []
        paced: list[str] = []

    state = Providers()
    state.fail, state.calls, state.paced = {}, [], []

    def build(provider, model):
        state.calls.append(provider)
        chat = AsyncMock()
        chat.ainvoke.side_effect = state.fail.get(provider)
        chat.ainvoke.return_value = AIMessage(content="pong", usage_metadata={
            "input_tokens": 7, "output_tokens": 2, "total_tokens": 9,
        })
        return chat

    async def wait(provider, model):
        state.paced.append(provider)

    monkeypatch.setattr("app.llm.registry._build_model", build)
    monkeypatch.setattr("app.llm.registry._rate_limiter.wait", wait)
    for name, value in {
        "llm_provider": "gemini", "llm_fallback_provider": "groq", "llm_cache_enabled": False,
    }.items():
        monkeypatch.setattr(f"app.llm.registry.settings.{name}", value)
    return state


async def test_the_offline_model_answers_in_text_and_in_typed_form(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")
    client = LLMClient(LLMRole.classify)
    plain = await client.ainvoke("anything")
    assert plain.provider == "stub" and plain.text and plain.structured is None
    typed = await client.ainvoke("anything", structured=Classification)
    assert typed.structured == Classification(intent="stub", confidence=0.95)


async def test_a_failing_provider_is_replaced_by_the_next(providers, monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 1)
    providers.fail["gemini"] = RuntimeError("down")
    outcome = await LLMClient(LLMRole.classify).ainvoke("hi")
    assert (outcome.provider, outcome.text) == ("groq", "pong")
    assert (outcome.tokens_in, outcome.tokens_out) == (7, 2)
    # every attempt waits for its turn, not only the first
    assert providers.calls == providers.paced == ["gemini", "groq"]

    providers.fail["groq"] = RuntimeError("down too")
    with pytest.raises(AllProvidersFailedError):
        await LLMClient(LLMRole.classify).ainvoke("hi")


async def test_no_time_is_wasted_on_errors_that_will_not_clear(providers, monkeypatch):
    """Out of quota was once retried with waits in between: a reply took 235s."""
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 3)
    providers.fail["gemini"] = RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded")
    for _ in range(2):
        assert (await LLMClient(LLMRole.classify).ainvoke("hi")).provider == "groq"
    # tried once, then left alone while it cools down
    assert providers.calls == ["gemini", "groq", "groq"]

    # when every provider is cooling down, trying beats giving up
    both = [("a", "x"), ("b", "y")]
    monkeypatch.setattr("app.llm.registry._cooldown_until", dict.fromkeys(both, 10**12))
    assert _usable_candidates(both) == both

    # a wrong key will not become right either
    monkeypatch.setattr("app.llm.registry._cooldown_until", {})
    providers.calls.clear()
    providers.fail["gemini"] = RuntimeError("Error code: 401 - invalid_api_key")
    await LLMClient(LLMRole.classify).ainvoke("hi")
    assert providers.calls == ["gemini", "groq"]


async def test_calls_are_paced_to_the_free_tier(monkeypatch):
    flash, lite = ("gemini", "gemini-3.8-flash"), ("gemini", "gemini-3.5-flash-lite")
    for calls, pause, waits in [
        ([flash] * 5, 0, []),  # its real limit: 5 a minute
        ([flash] * 6, 0, [60]),
        ([flash] * 5 + [lite], 0, []),  # each model has its own limit
        ([flash] * 6, 61, []),  # the minute has passed before the last call
        ([("stub", "stub")] * 100, 0, []),
    ]:
        clock, limiter = _patch_clock(monkeypatch), _RateLimiter()
        for model in calls[:-1]:
            await limiter.wait(*model)
        clock.now += pause
        await limiter.wait(*calls[-1])
        assert clock.sleep_calls == pytest.approx(waits, abs=0.1), (calls[-1], pause)


def test_each_role_can_have_its_own_route(monkeypatch):
    settings = "app.llm.registry.settings"
    route = [("gemini", "g-lite"), ("tokenrouter", "deepseek/x-free")]
    monkeypatch.setattr(f"{settings}.llm_provider", "tokenrouter")
    monkeypatch.setattr(
        f"{settings}.route_specialist", "gemini:g-lite, tokenrouter:deepseek/x-free"
    )
    assert LLMClient(LLMRole.specialist)._candidates == route
    with pytest.raises(ValueError):
        parse_route("g-lite")
    # the offline model ignores routes, so offline stays offline
    monkeypatch.setattr(f"{settings}.llm_provider", "stub")
    assert LLMClient(LLMRole.specialist)._candidates == [("stub", "stub")]


def test_groq_gpt_oss_gets_typed_replies_without_a_tool_call():
    assert _structured_options("groq", "openai/gpt-oss-120b") == {"method": "json_schema"}
    assert _structured_options("groq", "some/other-model") == {}
    assert _structured_options("gemini", "gemini-3.5-flash-lite") == {}
