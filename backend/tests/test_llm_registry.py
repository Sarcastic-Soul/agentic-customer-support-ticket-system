"""Which model answers, and what happens when one fails or runs out of quota.
No real API is called."""

from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from app.llm.pricing import estimate_cost_usd
from app.llm.registry import (
    AllProvidersFailedError,
    LLMClient,
    _build_model,
    _RateLimiter,
    _usable_candidates,
    parse_route,
)
from app.llm.roles import LLMRole


@pytest.fixture(autouse=True)
def _known_routes(monkeypatch):
    """The real .env sets its own routes; tests use these two providers."""
    from app.llm.registry import settings

    monkeypatch.setattr(settings, "llm_provider", "live")
    monkeypatch.setattr(settings, "llm_route", "nebius:big, gemini:small")
    monkeypatch.setattr(settings, "llm_cache_enabled", False)
    for role in LLMRole:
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
    """Nebius first, Gemini second. Set providers.fail[name] to break one;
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
    providers.fail["nebius"] = RuntimeError("down")
    outcome = await LLMClient(LLMRole.classify).ainvoke("hi")
    assert (outcome.provider, outcome.text) == ("gemini", "pong")
    assert (outcome.tokens_in, outcome.tokens_out) == (7, 2)
    # every attempt waits for its turn, not only the first
    assert providers.calls == providers.paced == ["nebius", "gemini"]

    providers.fail["gemini"] = RuntimeError("down too")
    with pytest.raises(AllProvidersFailedError):
        await LLMClient(LLMRole.classify).ainvoke("hi")


async def test_no_time_is_wasted_on_errors_that_will_not_clear(providers, monkeypatch):
    """Out of quota was once retried with waits in between: a reply took 235s."""
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 3)
    providers.fail["nebius"] = RuntimeError("429 rate_limit_exceeded")
    for _ in range(2):
        assert (await LLMClient(LLMRole.classify).ainvoke("hi")).provider == "gemini"
    # tried once, then left alone while it cools down
    assert providers.calls == ["nebius", "gemini", "gemini"]

    # when every provider is cooling down, trying beats giving up
    both = [("a", "x"), ("b", "y")]
    monkeypatch.setattr("app.llm.registry._cooldown_until", dict.fromkeys(both, 10**12))
    assert _usable_candidates(both) == both

    # a wrong key will not become right either
    monkeypatch.setattr("app.llm.registry._cooldown_until", {})
    providers.calls.clear()
    providers.fail["nebius"] = RuntimeError("Error code: 401 - invalid_api_key")
    await LLMClient(LLMRole.classify).ainvoke("hi")
    assert providers.calls == ["nebius", "gemini"]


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
    monkeypatch.setattr(f"{settings}.route_specialist", "gemini:g-lite, nebius:org/x@low")
    route = [("gemini", "g-lite"), ("nebius", "org/x@low")]
    assert LLMClient(LLMRole.specialist)._candidates == route
    assert LLMClient(LLMRole.verify)._candidates == [("nebius", "big"), ("gemini", "small")]
    with pytest.raises(ValueError):
        parse_route("g-lite")
    # no route at all says what to set, instead of failing on the first message
    monkeypatch.setattr(f"{settings}.llm_route", "")
    with pytest.raises(ValueError, match="LLM_ROUTE"):
        LLMClient(LLMRole.verify)
    # the offline model ignores routes, so offline stays offline
    monkeypatch.setattr(f"{settings}.llm_provider", "stub")
    assert LLMClient(LLMRole.specialist)._candidates == [("stub", "stub")]


def test_the_reasoning_effort_is_split_from_the_model_id(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.nebius_api_key", "test")
    for route, name, effort in [("org/x@none", "org/x", "none"), ("org/x", "org/x", None)]:
        chat = _build_model("nebius", route)
        assert (chat.model_name, chat.reasoning_effort) == (name, effort)
        assert estimate_cost_usd(route, 10, 10) == estimate_cost_usd(name, 10, 10)
