"""Gemini Decisions API client (model id from .env, settings.decision_model).

A "system one" model: it answers typed questions about an input with
calibrated probabilities instead of generating text. Three question types:
  noul   - yes/no, returns a yes-probability
  choice - one of 2-255 labelled options (criteria = {label: description})
  score  - a level on a 2-255 step rubric (criteria = {level: description})

Request shape (verified against the live API 2026-12-02, not in the
generate-content docs):
  POST {base}/decisions, key in the x-goog-api-key header
  {"model": ..., "input": "...", "questions": {name: {"type": ..., "instructions": ...,
   "criteria": {...}}}}
Response: {"answers": {name: {"type", "confidence", "choice"|"noul"|"score",
"probabilities"}}, "usage": {"total_input_tokens": ...}}

Used where a label plus a trustworthy confidence is all we need (intent
routing), so the classify step is fast and its confidence is calibrated
rather than self-reported by a generative model.
"""

import asyncio
import time
from dataclasses import dataclass

import httpx

from app.config import settings
from app.logging import get_logger

logger = get_logger(__name__)

_RETRYABLE = {429, 500, 502, 503, 504}


class DecisionError(RuntimeError):
    pass


@dataclass(frozen=True)
class DecisionOutcome:
    answers: dict
    model: str
    tokens_in: int
    latency_ms: int


def choice_question(instructions: str, criteria: dict[str, str]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def noul_question(instructions: str) -> dict:
    return {"type": "noul", "instructions": instructions}


async def decide(input_text: str, questions: dict[str, dict]) -> DecisionOutcome:
    if not settings.gemini_api_key:
        raise DecisionError("GEMINI_API_KEY not set")
    url = f"{settings.decision_base_url}/decisions"
    body = {"model": settings.decision_model, "input": input_text, "questions": questions}
    start = time.monotonic()
    last_error = ""
    # In a header, never in the URL: httpx logs every URL it calls, so a key in
    # the query string ends up in the logs.
    headers = {"x-goog-api-key": settings.gemini_api_key}
    async with httpx.AsyncClient(
        timeout=settings.llm_timeout_seconds, headers=headers
    ) as client:
        for attempt in range(settings.llm_max_retries):
            try:
                resp = await client.post(url, json=body)
            except httpx.HTTPError as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if resp.status_code == 200:
                    data = resp.json()
                    answers = data.get("answers")
                    if not isinstance(answers, dict):
                        raise DecisionError(f"no answers in response: {str(data)[:200]}")
                    usage = data.get("usage") or {}
                    return DecisionOutcome(
                        answers=answers,
                        model=settings.decision_model,
                        tokens_in=int(usage.get("total_input_tokens") or 0),
                        latency_ms=int((time.monotonic() - start) * 1000),
                    )
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if resp.status_code not in _RETRYABLE:
                    break
            logger.warning("decision_call_failed", attempt=attempt + 1, error=last_error)
            if attempt + 1 < settings.llm_max_retries:
                await asyncio.sleep(min(2**attempt, 8))
    raise DecisionError(last_error or "decision call failed")
