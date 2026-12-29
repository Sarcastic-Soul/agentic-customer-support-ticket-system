"""The decision-engine classify path. The Decisions API
is never called here - `decide` is replaced with canned answers shaped like
the real response (captured from the live API 2026-12-02)."""

import httpx
import pytest

from app.agent.nodes import classify as classify_mod
from app.agent.nodes.classify import classify_node, pick_from_decision
from app.llm.decision import DecisionError, DecisionOutcome, decide
from app.llm.registry import LLMOutcome


def _answers(probs: dict[str, float], access: float = 0.9) -> dict:
    top = max(probs, key=probs.get)
    return {
        "intent": {
            "type": "choice", "choice": top, "confidence": probs[top], "probabilities": probs,
        },
        "requires_account_access": {"type": "noul", "noul": access, "confidence": access},
    }


def test_reading_the_probabilities():
    for probs, intent, confidence, secondary in [
        ({"order_status": 0.97, "delivery_issue": 0.02, "chitchat": 0.01},
         "order_status", 0.97, None),
        # two requests in one message: 0.58 alone would look unsure
        ({"billing_dispute": 0.58, "order_status": 0.41, "chitchat": 0.01},
         "billing_dispute", 0.99, "order_status"),
        # "thanks" split between small-talk labels is not unsure
        ({"feedback": 0.57, "chitchat": 0.42, "human_request": 0.01}, "feedback", 0.99, None),
        ({"feedback": 0.50, "order_status": 0.40, "chitchat": 0.10},
         "feedback", None, "order_status"),
        # a weak second choice is not a second request
        ({"refund_request": 0.85, "refund_status": 0.12, "unknown": 0.03},
         "refund_request", 0.85, None),
        ({"not_a_real_intent": 0.9, "chitchat": 0.1}, "unknown", None, None),
    ]:
        got = pick_from_decision(_answers(probs))
        assert (got[0], got[2], got[3]) == (intent, secondary, True), probs
        assert confidence is None or got[1] == pytest.approx(confidence), probs


def _state() -> dict:
    return {"run_id": 1, "history": [], "latest_message": "where is ORD-10001"}


def _config() -> dict:
    return {"configurable": {"session": object()}}


async def _noop(*args, **kwargs):
    return None


async def test_classify_node_uses_decision_engine(monkeypatch):
    monkeypatch.setattr(classify_mod.settings, "classify_engine", "decision")
    monkeypatch.setattr(classify_mod.settings, "llm_provider", "tokenrouter")
    monkeypatch.setattr(classify_mod, "emit_progress", _noop)
    recorded = {}

    async def fake_record(session, **kwargs):
        recorded.update(kwargs)

    async def fake_decide(text, questions):
        assert set(questions) == {"intent", "requires_account_access"}
        assert "ORD-10001" in text
        return DecisionOutcome(
            answers=_answers({"order_status": 0.96, "delivery_issue": 0.04}),
            model="gemini-decision-1", tokens_in=120, latency_ms=900,
        )

    monkeypatch.setattr(classify_mod, "record_step", fake_record)
    monkeypatch.setattr(classify_mod, "decide", fake_decide)

    result = await classify_node(_state(), _config())
    assert result == {"intent": "order_status", "intent_confidence": 0.96, "secondary_intent": None}
    assert recorded["model"] == "gemini-decision:gemini-decision-1"
    assert recorded["output"]["probabilities"]["order_status"] == 0.96


async def test_classify_node_falls_back_to_llm_when_decision_fails(monkeypatch):
    monkeypatch.setattr(classify_mod.settings, "classify_engine", "decision")
    # Non-stub so the decision path is tried; get_llm is faked below, so
    # nothing goes over the network.
    monkeypatch.setattr(classify_mod.settings, "llm_provider", "tokenrouter")
    monkeypatch.setattr(classify_mod, "emit_progress", _noop)
    monkeypatch.setattr(classify_mod, "record_step", _noop)

    async def failing_decide(text, questions):
        raise DecisionError("HTTP 503")

    llm_called = {}

    class FakeClient:
        async def ainvoke(self, prompt, structured=None):
            llm_called["yes"] = True
            return LLMOutcome(
                text=None,
                structured=structured(intent="order_status", confidence=0.8,
                                      requires_account_access=True),
                provider="stub", model="stub", tokens_in=0, tokens_out=0,
                latency_ms=1, attempts=1,
            )

    monkeypatch.setattr(classify_mod, "decide", failing_decide)
    monkeypatch.setattr(classify_mod, "get_llm", lambda role: FakeClient())

    result = await classify_node(_state(), _config())
    assert llm_called
    assert result["intent"] == "order_status"
    assert result["intent_confidence"] == 0.8


async def test_the_api_key_never_reaches_the_url_or_the_logs(monkeypatch, caplog):
    seen = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"answers": {}, "usage": {}})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        "app.llm.decision.httpx.AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(answer), **kw),
    )
    monkeypatch.setattr("app.llm.decision.settings.gemini_api_key", "not-a-real-key")
    with caplog.at_level("DEBUG"):
        await decide("where is my order", {})
    assert seen[0].headers["x-goog-api-key"] == "not-a-real-key"
    assert "not-a-real-key" not in str(seen[0].url)
    assert "not-a-real-key" not in caplog.text
