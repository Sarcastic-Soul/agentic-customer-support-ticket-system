from langchain_core.runnables import RunnableConfig

from app.agent.specialists import pick_specialists
from app.agent.state import AgentState
from app.config import settings
from app.policy.triggers import (
    check_hard_triggers,
    check_intent_triggers,
    mentions_order_number,
)


async def hard_route_node(state: AgentState, config: RunnableConfig) -> dict:
    """Deterministic + early judgemental checks, before any tool call is
    spent. Sets escalation_reason_code/priority if a trigger fires;
    route_after_hard_route (the graph's conditional edge) reads it and skips
    straight to escalate, saving the supervisor/retrieve/specialist round trip entirely
    for the cases that were never going to be auto-resolved anyway.
    """
    # A person has seen this message and handed it back to the AI, so it does
    # not bounce straight back to them.
    if state.get("human_note"):
        return {}

    # Before the confidence check below: a message that might be about someone
    # getting hurt must not be answered with "could you tell me more?".
    hard = (
        state.get("person_trigger")  # the original wording, read in prepare
        or check_hard_triggers(state["latest_message"])
        or check_intent_triggers(state["intent"], state.get("secondary_intent"))
    )
    if hard is not None:
        reason_code, priority = hard
        return {"escalation_reason_code": reason_code, "escalation_priority": priority}

    if state["ai_turns"] >= settings.max_ai_turns:
        return {"escalation_reason_code": "turn_budget_exceeded", "escalation_priority": "P3"}

    confidence = state["intent_confidence"]
    # 85% sure that nothing on the list fits is still not knowing what they
    # want, and "maybe a complaint" doesn't say about what
    unclear = state["intent"] == "unknown" and state.get("secondary_intent") in (
        None, "unknown", "complaint",
    )
    if unclear or (confidence is not None and confidence < settings.intent_confidence_min):
        # An order number is named and the customer is known (customer_id is
        # trusted state): look the order up and answer from the data instead
        # of asking what they mean. Found live: "why was ORD-10002 cancelled?
        # put it back" came back order_modify at 0.47 and got a question.
        # With no specialist for the intent (complaint, unknown), it is
        # treated as an order question so a specialist does the lookup.
        past_customer_text = [m["body"] for m in state["history"] if m["role"] == "customer"]
        if mentions_order_number(state["latest_message"], *past_customer_text):
            if pick_specialists(state["intent"], state.get("secondary_intent")):
                return {}
            return {"intent": "order_status"}
        # Unsure what the customer wants: ask, don't hand off. A human is
        # only pulled in once the customer has stayed unclear through
        # settings.max_clarifications questions in a row.
        if state.get("clarifications", 0) < settings.max_clarifications:
            return {"tool_group": "clarify"}
        return {"escalation_reason_code": "low_intent_confidence", "escalation_priority": "P3"}

    return {}


def route_after_hard_route(state: AgentState) -> str:
    if state.get("escalation_reason_code"):
        return "escalate"
    if state.get("tool_group") == "clarify":
        return "clarify"
    return "supervisor"
