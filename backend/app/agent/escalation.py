"""Builds the handoff packet - the thing that turns "the AI gave up" into
"the AI did the first 80% of the work".
`summary` and `suggested_reply` are LLM-generated; everything else here is
assembled deterministically from state, never authored by the model - the
timeline and entities must be facts a human can trust without re-verifying.
"""

from datetime import UTC, datetime

from app.agent.nodes.answer import format_history
from app.agent.prompts import load_prompt
from app.agent.state import AgentState
from app.config import settings
from app.llm.registry import get_llm
from app.llm.roles import LLMRole
from app.models import Customer, Ticket

REASON_DETAIL = {
    "customer_requested_human": "The customer explicitly asked to speak with a person.",
    "abusive_or_distress": (
        "The customer may be in distress or at risk of harming themselves - read this first."
    ),
    "safety_hazard": (
        "The customer says a product hurt someone or is dangerous. Check they are safe, then "
        "stop further sales of the item if needed."
    ),
    "account_security": (
        "Someone else may be using this customer's account or card. Confirm who you are "
        "talking to before changing anything."
    ),
    "legal_or_regulatory": (
        "The message references legal action, chargebacks, or a regulatory complaint."
    ),
    "turn_budget_exceeded": "The AI has not resolved this after several turns.",
    "low_intent_confidence": (
        "The AI was not confident enough in classifying what the customer needs."
    ),
    "policy_limit_exceeded": (
        "A requested action was denied by policy and requires human approval."
    ),
    "knowledge_gap": "The knowledge base and available tools don't cover this question.",
    "ungrounded_answer": (
        "The AI's draft reply failed a groundedness check after every repair attempt."
    ),
    "agent_conflict": (
        "Two AI specialists proposed actions on the same order that no conflict rule "
        "settles. Nothing was changed - see the proposals below and pick one."
    ),
}

def handoff_reply(reason_code: str, reference: str) -> str:
    """What the customer hears when a person takes over. Fixed text, never
    written by a model: these are the messages that must not go wrong."""
    follow_up = f"A person from our team will reply to you here. Your reference is {reference}."
    if reason_code == "abusive_or_distress":
        return (
            "I'm really sorry you're going through this, and I'm glad you told us. If you "
            f"might hurt yourself or are in danger, please call {settings.emergency_number} "
            f"now. You can also talk to someone at {settings.crisis_line}. {follow_up}"
        )
    if reason_code == "safety_hazard":
        return (
            "I'm sorry this happened. Please stop using the product and keep it away from "
            "people. If anyone is hurt or there is still a risk, call "
            f"{settings.emergency_number}. Keep the product and any photos if it is safe "
            f"to do so. {follow_up}"
        )
    if reason_code == "account_security":
        return (
            "Thanks for telling us, we're taking this seriously. If your card was used, ask "
            "your bank to block it now. Please don't share any codes or card numbers here. "
            f"{follow_up}"
        )
    return (
        f"I've passed this to our support team, reference {reference}. "
        "They'll follow up shortly."
    )


REQUIRED_SKILL = {
    "policy_limit_exceeded": "refunds",
    "knowledge_gap": None,
    "ungrounded_answer": None,
    "agent_conflict": None,
}


async def build_handoff_packet(
    state: AgentState, *, ticket: Ticket, customer: Customer
) -> dict:
    reason_code = state["escalation_reason_code"]
    reason_detail = REASON_DETAIL.get(reason_code, reason_code)

    summary_prompt = load_prompt(
        "summarize_escalation",
        reason_code=reason_code,
        reason_detail=reason_detail,
        history=format_history(state["history"]),
        message=state["latest_message"],
        tool_results="\n".join(
            f"{r['tool']}({r['args']}) -> {r['result']}" for r in state["tool_results"]
        )
        or "(none)",
    )
    client = get_llm(LLMRole.summarize)
    summary_outcome = await client.ainvoke(summary_prompt)
    summary = summary_outcome.text or state["latest_message"]

    timeline = [{"who": "customer", "what": state["latest_message"]}]
    for r in state["tool_results"]:
        timeline.append({"who": "ai", "what": f"Called {r['tool']}({r['args']}) -> {r['result']}"})
    if state.get("draft"):
        timeline.append({"who": "ai", "what": f"Drafted (not sent): {state['draft']}"})
    for c in state.get("conflicts") or []:
        timeline.append({
            "who": "system",
            "what": f"Conflict ({c['kind']}, {c['subject']}): {c['detail']} "
            f"Rule {c['rule']} -> {c['resolution']}.",
        })
    timeline.append({"who": "system", "what": f"Escalated: {reason_detail}"})

    entities: dict[str, str] = {}
    for r in state["tool_results"]:
        for key in ("order_number", "txn_ref"):
            if key in r["args"]:
                entities[key] = r["args"][key]
        if "amount" in r["args"]:
            entities["amount"] = str(r["args"]["amount"])

    return {
        "ticket_reference": ticket.reference,
        "escalation_reason": reason_code,
        "reason_detail": reason_detail,
        "priority": state["escalation_priority"],
        "required_skill": REQUIRED_SKILL.get(reason_code),
        "customer": {
            "id": customer.id,
            "name": customer.full_name,
            "tier": customer.tier,
            "verified": customer.verified,
        },
        "summary": summary,
        "timeline": timeline,
        "entities": entities,
        "suggested_reply": state.get("draft"),
        "specialists": state.get("specialists") or [],
        "agent_conflicts": state.get("conflicts") or [],
        "ai_confidence": state.get("intent_confidence"),
        "intent": state.get("intent"),
        "generated_at": datetime.now(UTC).isoformat(),
    }
