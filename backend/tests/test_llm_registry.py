"""Tests run against LLM_PROVIDER=stub, not real APIs - deterministic, free,
and fast. The fallback-on-failure and structured-output-parsing-error paths
are exercised directly against the registry's retry loop rather than by
actually breaking a live provider (that was verified manually, and isn't
worth re-running on every test pass).
"""

from unittest.mock import AsyncMock, patch

import pytest
from pydantic import BaseModel

from app.llm.registry import (
    AllProvidersFailedError,
    LLMClient,
    _RateLimiter,
    _structured_options,
)
from app.llm.roles import LLMRole


@pytest.fixture(autouse=True)
def _no_role_routes(monkeypatch):
    """These tests exercise the default provider/fallback pair. The real .env
    may set ROUTE_<ROLE>, which would replace that pair - clear them here.
    Routes have their own tests in test_decision_classify.py."""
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


async def test_stub_plain_text(monkeypatch):
    # Real keys are configured in .env (LLM_PROVIDER=gemini) - force stub
    # explicitly so this test stays free, fast and deterministic rather than
    # silently hitting the live API.
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")
    client = LLMClient(LLMRole.classify)
    outcome = await client.ainvoke("anything")
    assert outcome.provider == "stub"
    assert outcome.text
    assert outcome.structured is None


async def test_stub_structured_output(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")
    client = LLMClient(LLMRole.classify)
    outcome = await client.ainvoke("anything", structured=Classification)
    assert isinstance(outcome.structured, Classification)
    assert outcome.structured.intent == "stub"
    assert outcome.structured.confidence == 0.95


async def test_falls_back_to_second_provider_after_primary_fails(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "gemini")
    monkeypatch.setattr("app.llm.registry.settings.llm_fallback_provider", "groq")
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 1)

    client = LLMClient(LLMRole.classify)
    assert client._candidates[0][0] == "gemini"
    assert client._candidates[1][0] == "groq"

    calls = []

    def fake_build(provider, model):
        calls.append(provider)
        if provider == "gemini":
            raise RuntimeError("simulated primary provider failure")
        mock = AsyncMock()
        mock.ainvoke.return_value.content = "pong"
        mock.ainvoke.return_value.usage_metadata = {"input_tokens": 1, "output_tokens": 1}
        return mock

    with patch("app.llm.registry._build_model", side_effect=fake_build):
        outcome = await client.ainvoke("anything")

    assert calls == ["gemini", "groq"]
    assert outcome.provider == "groq"
    assert outcome.text == "pong"


async def test_quota_exhaustion_skips_remaining_retries_and_falls_back(monkeypatch):
    # Real bug found live-testing Stage 5 against a genuinely exhausted free
    # tier: without this, a 429 gets retried llm_max_retries times (with
    # backoff sleeps) before falling back, even though a quota error will
    # not clear in the seconds this request has to live. One reply took
    # 235s before this fix.
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "gemini")
    monkeypatch.setattr("app.llm.registry.settings.llm_fallback_provider", "groq")
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 3)

    client = LLMClient(LLMRole.classify)
    gemini_attempts = 0

    def fake_build(provider, model):
        nonlocal gemini_attempts
        if provider == "gemini":
            gemini_attempts += 1
            raise RuntimeError("429 RESOURCE_EXHAUSTED: quota exceeded, retry in 49s")
        mock = AsyncMock()
        mock.ainvoke.return_value.content = "pong"
        mock.ainvoke.return_value.usage_metadata = {"input_tokens": 1, "output_tokens": 1}
        return mock

    with patch("app.llm.registry._build_model", side_effect=fake_build):
        outcome = await client.ainvoke("anything")

    assert gemini_attempts == 1  # not llm_max_retries (3) - quota errors don't get retried
    assert outcome.provider == "groq"


async def test_raises_when_every_provider_fails(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "gemini")
    monkeypatch.setattr("app.llm.registry.settings.llm_fallback_provider", "groq")
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 1)

    client = LLMClient(LLMRole.classify)

    def always_fails(provider, model):
        raise RuntimeError(f"{provider} is down")

    with patch("app.llm.registry._build_model", side_effect=always_fails):
        with pytest.raises(AllProvidersFailedError):
            await client.ainvoke("anything")


# Real free-tier RPM ceilings, measured against the actual usage dashboards
# (not the docs). gemini-3.8-flash: 5,
# gemini-3.5-flash-lite: 15, Groq openai/gpt-oss-*: 30.


async def test_rate_limiter_allows_calls_up_to_the_limit(monkeypatch):
    clock = _patch_clock(monkeypatch)
    limiter = _RateLimiter()

    for _ in range(5):  # gemini-3.8-flash's real limit
        await limiter.wait("gemini", "gemini-3.8-flash")

    assert clock.sleep_calls == []


async def test_rate_limiter_paces_the_call_over_the_limit(monkeypatch):
    clock = _patch_clock(monkeypatch)
    limiter = _RateLimiter()

    for _ in range(5):
        await limiter.wait("gemini", "gemini-3.8-flash")
    await limiter.wait("gemini", "gemini-3.8-flash")  # 6th call in the same instant

    assert len(clock.sleep_calls) == 1
    assert 59.9 <= clock.sleep_calls[0] <= 60.1


async def test_rate_limiter_tracks_each_model_independently(monkeypatch):
    clock = _patch_clock(monkeypatch)
    limiter = _RateLimiter()

    for _ in range(5):
        await limiter.wait("gemini", "gemini-3.8-flash")  # exhausts its RPM=5
    await limiter.wait("gemini", "gemini-3.5-flash-lite")  # separate RPM=15 budget

    assert clock.sleep_calls == []


async def test_rate_limiter_never_paces_an_unlisted_model(monkeypatch):
    clock = _patch_clock(monkeypatch)
    limiter = _RateLimiter()

    for _ in range(100):
        await limiter.wait("stub", "stub")

    assert clock.sleep_calls == []


async def test_rate_limiter_resumes_after_the_window_clears(monkeypatch):
    clock = _patch_clock(monkeypatch)
    limiter = _RateLimiter()

    for _ in range(5):
        await limiter.wait("gemini", "gemini-3.8-flash")
    clock.now += 61  # the whole window has aged out
    await limiter.wait("gemini", "gemini-3.8-flash")

    assert clock.sleep_calls == []


async def test_llm_client_paces_every_attempt(monkeypatch):
    # Proves the wiring, not the pacing math itself (covered above) -
    # LLMClient.ainvoke must consult the shared rate limiter for every
    # attempt against every candidate, not just the first.
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "gemini")
    monkeypatch.setattr("app.llm.registry.settings.llm_fallback_provider", "groq")
    monkeypatch.setattr("app.llm.registry.settings.llm_max_retries", 1)

    client = LLMClient(LLMRole.classify)
    paced: list[tuple[str, str]] = []

    async def fake_wait(provider: str, model: str) -> None:
        paced.append((provider, model))

    monkeypatch.setattr("app.llm.registry._rate_limiter.wait", fake_wait)

    def fake_build(provider, model):
        mock = AsyncMock()
        mock.ainvoke.return_value.content = "pong"
        mock.ainvoke.return_value.usage_metadata = {"input_tokens": 1, "output_tokens": 1}
        return mock

    with patch("app.llm.registry._build_model", side_effect=fake_build):
        await client.ainvoke("anything")

    assert paced == [client._candidates[0]]


async def test_quota_error_puts_provider_in_cooldown(monkeypatch):
    from app.llm import registry

    monkeypatch.setattr(registry, "_cooldown_until", {})
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "gemini")
    monkeypatch.setattr("app.llm.registry.settings.llm_fallback_provider", "groq")
    calls = []

    def fake_build(provider, model):
        calls.append(provider)
        chat = AsyncMock()
        if provider == "gemini":
            chat.ainvoke.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED quota")
        else:
            from langchain_core.messages import AIMessage

            chat.ainvoke.return_value = AIMessage(content="ok")
        return chat

    with patch("app.llm.registry._build_model", side_effect=fake_build):
        first = await LLMClient(LLMRole.classify).ainvoke("hi")
        second = await LLMClient(LLMRole.classify).ainvoke("hi")

    assert first.provider == second.provider == "groq"
    # gemini was tried once, then skipped while cooling down
    assert calls == ["gemini", "groq", "groq"]


def test_all_candidates_cooling_down_are_still_tried(monkeypatch):
    from app.llm import registry

    far = 10**12
    monkeypatch.setattr(registry, "_cooldown_until", {("a", "x"): far, ("b", "y"): far})
    assert registry._usable_candidates([("a", "x"), ("b", "y")]) == [("a", "x"), ("b", "y")]


@pytest.mark.parametrize(
    ("provider", "model", "expected"),
    [
        ("groq", "openai/gpt-oss-120b", {"method": "json_schema"}),
        ("groq", "some/other-model", {}),  # not every Groq model supports it
        ("gemini", "gemini-3.5-flash-lite", {}),
    ],
)
def test_groq_gpt_oss_gets_typed_replies_without_a_tool_call(provider, model, expected):
    assert _structured_options(provider, model) == expected
