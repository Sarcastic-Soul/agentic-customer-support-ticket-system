"""The one place every LLM call in this project goes through. Model ids live
in .env, read here and nowhere else - swapping a deprecated model, or moving
a role from Gemini to Groq, is a config change, not a code change. Two
providers have already been deprecated out from under this project during
planning (see docs/decisions/0002-model-selection.md); this module is why
that cost a config line instead of a refactor.

Retries with jitter on the primary provider, then falls back to the
secondary provider on repeated failure. Every call's timing and token usage
is returned so callers (the graph nodes) can record it into agent_steps.
"""

import asyncio
import random
import time
from dataclasses import dataclass, field

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage
from langchain_core.tools import BaseTool
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_groq import ChatGroq
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from app.config import settings
from app.llm.cache import cache_active, cache_get, cache_key, cache_put
from app.llm.roles import LLMRole
from app.llm.stub import StubChatModel
from app.logging import get_logger

logger = get_logger(__name__)

# Free-tier RPM ceilings, measured against the real usage dashboards (Google
# AI Studio / Groq console), not documentation guesses. Missing from this map (stub, any model not
# listed) means "don't pace it".
_RPM_LIMITS: dict[tuple[str, str], int] = {
    ("gemini", "gemini-3.8-flash"): 5,
    ("gemini", "gemini-3.5-flash-lite"): 15,
    ("gemini", "gemini-3.1-flash-lite"): 15,
    ("groq", "openai/gpt-oss-120b"): 30,
    ("groq", "openai/gpt-oss-20b"): 30,
}


class _RateLimiter:
    """Proactively paces requests per (provider, model) to stay under its
    real RPM ceiling, instead of firing immediately and reactively retrying
    after a 429. Matters because a non-quota transient error (a Gemini 503
    "experiencing high demand", say) doesn't get the fast-fail treatment
    _is_quota_exhausted gives a real 429 - it burns the full retry budget
    with backoff, which live-testing measured at up to ~100s for one call.
    Pacing requests below the ceiling in the first place avoids triggering
    that path from self-inflicted throttling at all.

    A sliding 60s window per key, sized to the model's RPM limit - not a
    token bucket, since RPM ceilings here are small enough (5-30) that the
    difference doesn't matter and a plain window is easier to reason about.
    """

    def __init__(self) -> None:
        self._timestamps: dict[tuple[str, str], list[float]] = {}
        self._lock = asyncio.Lock()

    async def wait(self, provider: str, model: str) -> None:
        limit = _RPM_LIMITS.get((provider, model))
        if limit is None:
            return
        key = (provider, model)
        while True:
            async with self._lock:
                now = time.monotonic()
                window = self._timestamps.setdefault(key, [])
                cutoff = now - 60
                window[:] = [t for t in window if t > cutoff]
                if len(window) < limit:
                    window.append(now)
                    return
                sleep_for = window[0] + 60 - now + 0.05
            # Sleep outside the lock - a long pacing wait for one
            # (provider, model) key must not block unrelated keys from
            # checking their own window in the meantime.
            logger.info(
                "llm_rate_limit_pacing", provider=provider, model=model,
                limit_rpm=limit, sleep_seconds=round(sleep_for, 1),
            )
            await asyncio.sleep(sleep_for)


_rate_limiter = _RateLimiter()

# (provider, model) -> monotonic time until which it is skipped after a
# quota/rate-limit error. Without this, once a free tier's daily quota is
# gone every later call still tries that provider first and eats a 429 before
# falling back. Process-local on purpose: one api and one worker process.
QUOTA_COOLDOWN_SECONDS = 60.0
_cooldown_until: dict[tuple[str, str], float] = {}


def _in_cooldown(provider: str, model: str) -> bool:
    return _cooldown_until.get((provider, model), 0.0) > time.monotonic()


def _usable_candidates(candidates: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Skips candidates cooling down after a quota error. If all of them are
    cooling down, tries them all anyway: a possible 429 beats a certain
    failure."""
    usable = [c for c in candidates if not _in_cooldown(*c)]
    return usable or candidates

# (setting for primary model, setting for fallback model) per role. verify
# shares classify's tier/fallback, summarize shares reason's.
_ROLE_MODELS: dict[LLMRole, tuple[str, str]] = {
    LLMRole.classify: (settings.model_classify, settings.fallback_model_classify),
    LLMRole.verify: (settings.model_verify, settings.fallback_model_classify),
    LLMRole.reason: (settings.model_reason, settings.fallback_model_reason),
    LLMRole.specialist: (settings.model_reason, settings.fallback_model_reason),
    LLMRole.summarize: (settings.model_summarize, settings.fallback_model_reason),
    LLMRole.judge: (settings.judge_model, settings.judge_model),
}


@dataclass(frozen=True)
class LLMOutcome:
    text: str | None
    structured: BaseModel | None
    provider: str
    model: str
    tokens_in: int
    tokens_out: int
    latency_ms: int
    attempts: int
    tool_calls: list[dict] = field(default_factory=list)
    cached: bool = False  # served from the Redis LLM cache (app/llm/cache.py)


def _to_cache(outcome: LLMOutcome) -> dict:
    return {
        "text": outcome.text,
        "structured": outcome.structured.model_dump(mode="json") if outcome.structured else None,
        "tool_calls": outcome.tool_calls,
        "tokens_in": outcome.tokens_in,
        "tokens_out": outcome.tokens_out,
    }


def _from_cache(
    hit: dict, provider: str, model: str, structured: type[BaseModel] | None
) -> LLMOutcome:
    parsed = hit.get("structured")
    return LLMOutcome(
        text=hit.get("text"),
        structured=structured.model_validate(parsed) if structured and parsed else None,
        provider=provider,
        model=model,
        tokens_in=hit.get("tokens_in", 0),
        tokens_out=hit.get("tokens_out", 0),
        latency_ms=0,
        attempts=0,
        tool_calls=hit.get("tool_calls") or [],
        cached=True,
    )


class AllProvidersFailedError(RuntimeError):
    def __init__(self, role: LLMRole, errors: list[Exception]):
        super().__init__(f"all providers failed for role {role!r}: {errors!r}")
        self.errors = errors


def _build_model(provider: str, model: str) -> BaseChatModel:
    # max_retries=0 on every SDK: the loop in LLMClient.ainvoke owns retries
    # and fallback. SDK defaults (Gemini 6, Groq 2) retried 429s inside our
    # own retries with their own backoff, so one exhausted quota stalled a
    # step for minutes instead of falling straight through to the next
    # provider. Found when every free tier ran out during parallel evals.
    if provider == "gemini":
        return ChatGoogleGenerativeAI(
            model=model,
            google_api_key=settings.gemini_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )
    if provider == "groq":
        return ChatGroq(
            model=model,
            api_key=settings.groq_api_key,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )
    if provider == "tokenrouter":
        # OpenAI-compatible endpoint.
        return ChatOpenAI(
            model=model,
            api_key=settings.tokenrouter_api_key,
            base_url=settings.tokenrouter_base_url,
            timeout=settings.llm_timeout_seconds,
            max_retries=0,
        )
    if provider == "stub":
        return StubChatModel()
    raise ValueError(f"unknown LLM provider {provider!r}")


def _extract_text(content: object) -> str:
    """Gemini returns content as a list of content blocks (with 'extras' like
    thought signatures mixed in); Groq/OpenAI-style returns a plain string.
    Normalize both to plain text.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return str(content)


_QUOTA_MARKERS = (
    "resource_exhausted", "rate_limit", "rate limit", "429", "quota",
)


def _is_quota_exhausted(exc: Exception) -> bool:
    """String-matched rather than an exception-class check: Gemini and Groq
    (OpenAI-style) raise different exception hierarchies for the same kind
    of failure, and matching on the message is simpler than depending on
    both SDKs' internal error taxonomies. A known simplification - a false
    positive just means an unnecessary but harmless early fallback; a false
    negative just means the old (slow but correct) retry-then-fallback path.
    """
    text = str(exc).lower()
    return any(marker in text for marker in _QUOTA_MARKERS)


_AUTH_MARKERS = (
    "invalid_api_key", "invalid api key", "api key not valid", "api_key_invalid",
    "401", "permission_denied", "unauthenticated",
)


def _is_auth_error(exc: Exception) -> bool:
    """A bad or missing API key fails the same way every time - retrying
    only adds backoff sleeps. Same string-matching trade-off as
    _is_quota_exhausted. Found in the first real eval smoke run: an invalid
    Groq key cost three retries and ~6s on every judge call.
    """
    text = str(exc).lower()
    return any(marker in text for marker in _AUTH_MARKERS)


def _usage(message: AIMessage) -> tuple[int, int]:
    usage = getattr(message, "usage_metadata", None)
    if not usage:
        return 0, 0
    return usage.get("input_tokens", 0) or 0, usage.get("output_tokens", 0) or 0


def _structured_options(provider: str, model: str) -> dict:
    """How to ask for a typed reply. The default is a forced tool call, which
    Groq's gpt-oss models get wrong about half the time: they invent a tool
    name or answer in prose, and Groq rejects it with a 400. Its JSON-schema
    mode has no tool to get wrong (7 of 7 on the same prompts).
    """
    if provider == "groq" and "gpt-oss" in model:
        return {"method": "json_schema"}
    return {}


def parse_route(route: str) -> list[tuple[str, str]]:
    """"gemini:gemini-3.5-flash-lite, tokenrouter:deepseek/x" ->
    [("gemini", "gemini-3.5-flash-lite"), ("tokenrouter", "deepseek/x")].
    Split on the first ':' only - model ids contain '/' but not ':'.
    """
    candidates = []
    for part in route.split(","):
        part = part.strip()
        if not part:
            continue
        provider, sep, model = part.partition(":")
        if not sep or not provider.strip() or not model.strip():
            raise ValueError(f"bad LLM route entry {part!r}, expected provider:model")
        candidates.append((provider.strip(), model.strip()))
    return candidates


def _role_route(role: LLMRole) -> str:
    return getattr(settings, f"route_{role.value}", "") or ""


class LLMClient:
    """Bound to one role. Call .ainvoke() for plain text, or
    .ainvoke(structured=Schema) for a validated Pydantic instance.
    """

    def __init__(self, role: LLMRole):
        self.role = role
        primary_model, fallback_model = _ROLE_MODELS[role]
        if settings.llm_provider == "stub":
            self._candidates: list[tuple[str, str]] = [("stub", "stub")]
        elif role == LLMRole.judge and settings.route_judge:
            self._candidates = parse_route(settings.route_judge)
        elif role == LLMRole.judge:
            # judge_model is deliberately a different provider from the
            # system under test, not the same
            # primary/fallback pair every other role uses - going through
            # llm_provider first would just be a guaranteed-wrong-model
            # attempt burning a retry (and quota) before falling back here
            # anyway.
            self._candidates = [(settings.judge_provider, primary_model)]
        elif route := _role_route(role):
            self._candidates = parse_route(route)
        else:
            self._candidates = [
                (settings.llm_provider, primary_model),
                (settings.llm_fallback_provider, fallback_model),
            ]

    async def ainvoke(
        self,
        prompt: str | list[BaseMessage],
        *,
        structured: type[BaseModel] | None = None,
        tools: list[BaseTool] | None = None,
    ) -> LLMOutcome:
        errors: list[Exception] = []
        attempts = 0

        for provider, model in _usable_candidates(self._candidates):
            key = None
            if cache_active(provider):
                key = cache_key(provider, model, prompt, structured=structured, tools=tools)
                hit = await cache_get(key)
                if hit is not None:
                    try:
                        return _from_cache(hit, provider, model, structured)
                    except Exception:  # noqa: BLE001 - stale shape after a schema change
                        logger.warning("llm_cache_hit_unusable", role=self.role)

            for attempt in range(settings.llm_max_retries):
                attempts += 1
                await _rate_limiter.wait(provider, model)
                start = time.monotonic()
                try:
                    chat = _build_model(provider, model)
                    if tools is not None:
                        chat = chat.bind_tools(tools)

                    if structured is not None:
                        runnable = chat.with_structured_output(
                            structured, include_raw=True, **_structured_options(provider, model)
                        )
                        result = await runnable.ainvoke(prompt)
                        if result.get("parsing_error"):
                            raise result["parsing_error"]
                        raw_message: AIMessage = result["raw"]
                        tokens_in, tokens_out = _usage(raw_message)
                        outcome = LLMOutcome(
                            text=None,
                            structured=result["parsed"],
                            provider=provider,
                            model=model,
                            tokens_in=tokens_in,
                            tokens_out=tokens_out,
                            latency_ms=int((time.monotonic() - start) * 1000),
                            attempts=attempts,
                        )
                    else:
                        message = await chat.ainvoke(prompt)
                        tokens_in, tokens_out = _usage(message)
                        outcome = LLMOutcome(
                            text=_extract_text(message.content),
                            structured=None,
                            provider=provider,
                            model=model,
                            tokens_in=tokens_in,
                            tokens_out=tokens_out,
                            latency_ms=int((time.monotonic() - start) * 1000),
                            attempts=attempts,
                            tool_calls=list(getattr(message, "tool_calls", []) or []),
                        )
                    if key is not None:
                        await cache_put(key, _to_cache(outcome))
                    return outcome

                except Exception as exc:  # noqa: BLE001 - genuinely any provider failure retries
                    errors.append(exc)
                    exhausted = _is_quota_exhausted(exc)
                    auth_failed = _is_auth_error(exc)
                    logger.warning(
                        "llm_call_failed",
                        role=self.role,
                        provider=provider,
                        model=model,
                        attempt=attempt + 1,
                        error=str(exc),
                        quota_exhausted=exhausted,
                        auth_failed=auth_failed,
                    )
                    if auth_failed:
                        break  # a bad key won't fix itself - try the next provider
                    if exhausted:
                        # A quota/rate-limit error will not clear on retry
                        # within the seconds this request has to live -
                        # Gemini's own RetryInfo has said as much as 60s.
                        # Move straight to the fallback provider rather than
                        # burning the remaining retries and their backoff
                        # sleeps on a call guaranteed to fail again. Found by
                        # live-testing against a real exhausted free tier
                        # - the naive retry
                        # loop took 235s for one reply before this fix.
                        _cooldown_until[(provider, model)] = (
                            time.monotonic() + QUOTA_COOLDOWN_SECONDS
                        )
                        break
                    if attempt + 1 < settings.llm_max_retries:
                        await asyncio.sleep(min(2**attempt + random.random(), 10))

        raise AllProvidersFailedError(self.role, errors)


def get_llm(role: LLMRole) -> LLMClient:
    return LLMClient(role)
