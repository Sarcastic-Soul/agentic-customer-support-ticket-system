"""Decision-engine classify path and per-role LLM routes. The Decisions API
is never called here - `decide` is replaced with canned answers shaped like
the real response (captured from the live API 2026-12-02)."""

import httpx
import pytest

from app.agent.nodes import classify as classify_mod
from app.agent.nodes.classify import _decision_spec, classify_node, pick_from_decision
from app.llm.decision import DecisionError, DecisionOutcome, decide
from app.llm.registry import LLMClient, parse_route
from app.llm.roles import LLMRole


def _answers(probs: dict[str, float], access: float = 0.9) -> dict:
    top = max(probs, key=probs.get)
    return {
        "intent": {
            "type": "choice", "choice": top, "confidence": probs[top], "probabilities": probs,
        },
        "requires_account_access": {"type": "noul", "noul": access, "confidence": access},
    }


def test_single_clear_intent():
    intent, conf, secondary, access = pick_from_decision(
        _answers({"order_status": 0.97, "delivery_issue": 0.02, "chitchat": 0.01})
    )
    assert (intent, secondary, access) == ("order_status", None, True)
    assert conf == pytest.approx(0.97)


def test_two_part_message_gets_secondary_and_combined_confidence():
    intent, conf, secondary, _ = pick_from_decision(
        _answers({"billing_dispute": 0.58, "order_status": 0.41, "chitchat": 0.01})
    )
    assert intent == "billing_dispute"
    assert secondary == "order_status"
    # 0.58 alone would fall under INTENT_CONFIDENCE_MIN (0.60) and hand off.
    assert conf == pytest.approx(0.99)


def test_thanks_split_between_small_talk_labels_is_not_unsure():
    intent, conf, secondary, _ = pick_from_decision(
        _answers({"feedback": 0.57, "chitchat": 0.42, "human_request": 0.01})
    )
    assert (intent, secondary) == ("feedback", None)
    assert conf == pytest.approx(0.99)


def test_small_talk_with_a_real_request_keeps_the_request():
    _, _, secondary, _ = pick_from_decision(
        _answers({"feedback": 0.50, "order_status": 0.40, "chitchat": 0.10})
    )
    assert secondary == "order_status"


def test_weak_second_choice_is_not_a_secondary_intent():
    intent, conf, secondary, _ = pick_from_decision(
        _answers({"refund_request": 0.85, "refund_status": 0.12, "unknown": 0.03})
    )
    assert secondary is None
    assert conf == pytest.approx(0.85)


def test_unknown_label_is_mapped_to_unknown():
    intent, _, _, _ = pick_from_decision(_answers({"not_a_real_intent": 0.9, "chitchat": 0.1}))
    assert intent == "unknown"


def test_decision_spec_covers_every_intent():
    _, criteria, access = _decision_spec()
    assert set(criteria) == set(classify_mod.INTENTS)
    assert all(criteria.values())
    assert access


def test_parse_route():
    assert parse_route("gemini:gemini-3.5-flash-lite, tokenrouter:deepseek/x-free") == [
        ("gemini", "gemini-3.5-flash-lite"),
        ("tokenrouter", "deepseek/x-free"),
    ]
    with pytest.raises(ValueError):
        parse_route("gemini-3.5-flash-lite")


def test_role_route_overrides_default_pair(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "tokenrouter")
    monkeypatch.setattr(
        "app.llm.registry.settings.route_specialist", "gemini:g-lite,tokenrouter:ds"
    )
    candidates = LLMClient(LLMRole.specialist)._candidates
    assert candidates == [("gemini", "g-lite"), ("tokenrouter", "ds")]


def test_stub_ignores_routes(monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")
    monkeypatch.setattr("app.llm.registry.settings.route_verify", "gemini:g-lite")
    assert LLMClient(LLMRole.verify)._candidates == [("stub", "stub")]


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
            from app.llm.registry import LLMOutcome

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
