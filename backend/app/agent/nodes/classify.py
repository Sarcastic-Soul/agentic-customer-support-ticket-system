from langchain_core.runnables import RunnableConfig
from pydantic import BaseModel

from app.agent.progress import emit_progress
from app.agent.prompts import load_prompt
from app.agent.state import AgentState
from app.agent.steps import record_step
from app.config import settings
from app.llm.decision import DecisionError, choice_question, decide, noul_question
from app.llm.registry import get_llm
from app.llm.roles import LLMRole
from app.logging import get_logger
from app.policy.triggers import PERSON_INTENTS

logger = get_logger(__name__)

# Second-choice probability at which the decision engine treats a message
# as asking for two things ("where is my order, and I was charged twice").
SECONDARY_MIN_PROB = 0.25

# Labels that get the same friendly reply. "Thanks, you guys are great" is
# split between the two, and that is not being unsure what to do.
SMALL_TALK = {"chitchat", "feedback"}

INTENTS = [
    "order_status", "order_cancel", "order_return", "order_modify",
    "delivery_issue", "damaged_or_missing_item",
    "refund_status", "refund_request", "payment_failed", "invoice_request", "billing_dispute",
    "product_question", "policy_question", "account_issue",
    "complaint", "feedback", "chitchat", "spam", "unknown",
    *sorted(PERSON_INTENTS),  # a person takes over, see policy/triggers.py
]


class Classification(BaseModel):
    intent: str
    confidence: float
    requires_account_access: bool
    secondary_intent: str | None = None


def _format_history(history: list[dict]) -> str:
    if not history:
        return "(no prior messages)"
    return "\n".join(f"{m['role']}: {m['body']}" for m in history)


def _decision_spec() -> tuple[str, dict[str, str], str]:
    """classify_decision.md: instructions, then `intent: description` lines,
    then the account-access question, separated by `---` lines."""
    head, intents_block, access = load_prompt("classify_decision").split("\n---\n")
    criteria = {}
    for line in intents_block.strip().splitlines():
        label, _, description = line.partition(":")
        criteria[label.strip()] = description.strip()
    return head.strip(), criteria, access.strip()


def pick_from_decision(answers: dict) -> tuple[str, float, str | None, bool]:
    """Turns a Decisions API answer into (intent, confidence, secondary,
    requires_account_access). When the second choice is strong enough to be a
    second request, the two together are what the message is about, so the
    confidence used for routing is their combined probability - otherwise a
    clear two-part message would look "unsure" and be handed off. The two
    small talk labels are added up for the same reason.
    """
    intent_answer = answers["intent"]
    probs = intent_answer.get("probabilities") or {}
    ranked = sorted(probs.items(), key=lambda kv: kv[1], reverse=True)
    intent = intent_answer.get("choice") or (ranked[0][0] if ranked else "unknown")
    if intent not in INTENTS:
        intent = "unknown"
    confidence = float(intent_answer.get("confidence") or probs.get(intent) or 0.0)
    if intent in SMALL_TALK:
        confidence = max(confidence, sum(probs.get(label, 0.0) for label in SMALL_TALK))

    secondary = None
    for label, prob in ranked:
        if label == intent or {label, intent} == SMALL_TALK:
            continue
        if prob >= SECONDARY_MIN_PROB and label in INTENTS and label not in ("unknown", "chitchat"):
            secondary = label
            confidence = min(1.0, confidence + prob)
        break

    access = answers.get("requires_account_access") or {}
    requires_access = float(access.get("noul") or 0.0) >= 0.5
    return intent, confidence, secondary, requires_access


async def _classify_with_decision(state: AgentState, session) -> dict:
    instructions, criteria, access_question = _decision_spec()
    input_text = (
        f"Earlier messages:\n{_format_history(state['history'])}\n\n"
        f"Latest customer message:\n{state['latest_message']}"
    )
    outcome = await decide(
        input_text,
        {
            "intent": choice_question(instructions, criteria),
            "requires_account_access": noul_question(access_question),
        },
    )
    intent, confidence, secondary, _ = pick_from_decision(outcome.answers)
    await record_step(
        session,
        run_id=state["run_id"],
        node="classify",
        model=f"gemini-decision:{outcome.model}",
        prompt=input_text,
        output={
            "intent": intent,
            "confidence": confidence,
            "secondary_intent": secondary,
            "probabilities": outcome.answers["intent"].get("probabilities"),
        },
        tokens_in=outcome.tokens_in,
        tokens_out=0,
        latency_ms=outcome.latency_ms,
    )
    return {"intent": intent, "intent_confidence": confidence, "secondary_intent": secondary}


async def classify_node(state: AgentState, config: RunnableConfig) -> dict:
    session = config["configurable"]["session"]
    await emit_progress(config, "classify", "Reading your message")

    if settings.classify_engine == "decision" and settings.llm_provider != "stub":
        try:
            return await _classify_with_decision(state, session)
        except (DecisionError, KeyError, ValueError) as exc:
            # Any failure falls through to the LLM classifier below.
            logger.warning("decision_classify_failed", error=str(exc)[:200])

    prompt = load_prompt(
        "classify",
        history=_format_history(state["history"]),
        message=state["latest_message"],
    )

    client = get_llm(LLMRole.classify)
    outcome = await client.ainvoke(prompt, structured=Classification)
    result = outcome.structured

    intent = result.intent if result and result.intent in INTENTS else "unknown"
    confidence = result.confidence if result else 0.0
    secondary = result.secondary_intent if result else None
    if secondary not in INTENTS or secondary == intent:
        secondary = None

    await record_step(
        session,
        run_id=state["run_id"],
        node="classify",
        model=f"{outcome.provider}:{outcome.model}",
        prompt=prompt,
        output=(
            {"intent": intent, "confidence": confidence, "secondary_intent": secondary}
            if result else None
        ),
        tokens_in=outcome.tokens_in,
        tokens_out=outcome.tokens_out,
        latency_ms=outcome.latency_ms,
    )

    return {"intent": intent, "intent_confidence": confidence, "secondary_intent": secondary}
