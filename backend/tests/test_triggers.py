"""When a person must take over. Every line here is a real way a customer might
put it; the near misses matter as much as the hits."""

import pytest
from sqlalchemy import select

from app.agent.escalation import REASON_DETAIL, handoff_reply
from app.agent.nodes.classify import INTENTS, _decision_spec
from app.agent.nodes.hard_route import hard_route_node
from app.agent.nodes.prepare import prepare_node
from app.agent.prompts import load_prompt
from app.ingress.pipeline import ingest_message
from app.models import AgentRun, Ticket
from app.policy.triggers import (
    PERSON_INTENTS,
    RULES,
    check_hard_triggers,
    check_intent_triggers,
)

HITS = {
    "customer_requested_human": [
        "I don't want to talk to a bot, connect me to a real person right now",
        "let me speak with your manager",
        "can I talk to someone from your team please",
        "get me a supervisor",
        "I need a human",
        "mujhe kisi insaan se baat karni hai",
    ],
    "legal_or_regulatory": [
        "my lawyer will be in touch",
        "I'll file a chargeback with my bank",
        "see you in consumer court",
        "I'm going to sue you",
        "I will take this to court",
    ],
    "abusive_or_distress": ["I just want to die", "I'm thinking of killing myself"],
    "safety_hazard": [
        "the charger caught fire last night",
        "your blender gave my son a nasty shock",
        "the earbuds burned my ear",
        "the battery exploded",
    ],
    "account_security": [
        "I think my account got hacked",
        "someone else used my card on your site",
        "I didn\u2019t place this order",
        "there is an unauthorized transaction from you",
    ],
}

NEAR_MISSES = [
    "are you a real person?",
    "am I talking to a real human or a bot",
    "I'm a lawyer and I need a desk lamp for my office",
    "what is a chargeback?",
    "the delivery agent was rude to me",
    "is the fire extinguisher in stock",
    "these prices are a shock",
    "your sale is on fire, love it",
    "why was my order cancelled? I never asked for that",
    "I was charged twice, please refund the extra charge",
    "you people are useless idiots, fix my order now",
    "I want a refund of 4200",
]


@pytest.mark.parametrize(
    ("reason", "text"), [(reason, text) for reason, texts in HITS.items() for text in texts]
)
def test_clear_wording_reaches_a_person(reason, text):
    result = check_hard_triggers(text)
    assert result is not None and result[0] == reason


@pytest.mark.parametrize("text", NEAR_MISSES)
def test_similar_words_do_not(text):
    assert check_hard_triggers(text) is None


def test_the_most_serious_rule_wins():
    assert check_hard_triggers("get me a manager, the lamp caught fire") == ("safety_hazard", "P1")
    assert check_intent_triggers("human_request", "distress") == ("abusive_or_distress", "P1")


def test_the_classifier_knows_every_rule():
    _, criteria, _ = _decision_spec()
    prompt = load_prompt("classify", history="", message="")
    for rule in PERSON_INTENTS:
        assert rule in INTENTS and rule in criteria and rule in prompt
    for reason_code, _ in RULES.values():
        assert reason_code in REASON_DETAIL


def _state(**overrides) -> dict:
    return {
        "latest_message": "please help", "intent": "order_status", "secondary_intent": None,
        "intent_confidence": 0.9, "ai_turns": 0, "history": [], "clarifications": 0,
    } | overrides


async def test_an_unsure_classifier_still_brings_in_a_person_for_danger():
    result = await hard_route_node(_state(intent="safety_issue", intent_confidence=0.3), {})
    assert result == {"escalation_reason_code": "safety_hazard", "escalation_priority": "P1"}


async def test_a_second_request_for_a_person_counts():
    result = await hard_route_node(_state(secondary_intent="human_request"), {})
    assert result["escalation_reason_code"] == "customer_requested_human"


async def test_an_angry_customer_is_not_handed_off():
    assert await hard_route_node(_state(intent="complaint"), {}) == {}


@pytest.mark.parametrize("secondary", [None, "complaint"])
async def test_being_sure_nothing_fits_still_counts_as_unclear(secondary):
    unclear = _state(intent="unknown", intent_confidence=0.85, secondary_intent=secondary)
    assert await hard_route_node(unclear, {}) == {"tool_group": "clarify"}
    asked_twice = {**unclear, "clarifications": 2}
    result = await hard_route_node(asked_twice, {})
    assert result["escalation_reason_code"] == "low_intent_confidence"


def test_urgent_handoffs_tell_the_customer_what_to_do_now():
    assert "14416" in handoff_reply("abusive_or_distress", "T-1")
    assert "stop using" in handoff_reply("safety_hazard", "T-1")
    assert "bank" in handoff_reply("account_security", "T-1")
    for reason_code in REASON_DETAIL:
        assert "T-1" in handoff_reply(reason_code, "T-1")


async def test_redaction_cannot_hide_a_request_for_a_person(session):
    """The rules read the original message, not the redacted one the model sees."""
    message = await ingest_message(
        session, channel="web", external_thread_id="trigger-raw", sender_external_id="trigger-raw",
        text="get me your manager", external_message_id="trigger-raw-1", raw_payload={},
    )
    run = AgentRun(ticket_id=None, message_id=message.id, thread_id="x", trigger="inbound_message")
    session.add(run)
    await session.flush()
    ticket = (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id == message.conversation_id)
        )
    ).scalar_one()
    state = _state(
        run_id=run.id, ticket_id=ticket.id, conversation_id=message.conversation_id,
        latest_message="get me your [REDACTED_NAME]",
    )
    config = {"configurable": {"session": session}}
    state |= await prepare_node(state, config)
    result = await hard_route_node(state, config)
    assert result["escalation_reason_code"] == "customer_requested_human"
