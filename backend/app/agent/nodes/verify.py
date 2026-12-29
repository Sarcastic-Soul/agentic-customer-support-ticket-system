from pydantic import BaseModel

from app.agent.nodes.answer import format_context, format_tool_results
from app.agent.progress import emit_progress
from app.agent.prompts import load_prompt
from app.agent.state import AgentState
from app.agent.steps import record_step
from app.config import settings
from app.llm.registry import get_llm
from app.llm.roles import LLMRole


class VerifyVerdict(BaseModel):
    problem: str
    grounded: bool
    answers_question: bool
    policy_safe: bool
    confidence: float


async def verify_node(state: AgentState, config) -> dict:
    """Groundedness/policy-safety gate before anything reaches a customer.
    Up to settings.max_verify_repairs repair attempts (re-run answer with
    the verdict's reasoning fed back), then escalate rather than loop. Also
    where the knowledge_gap trigger lives (nothing to answer from, after
    max_clarifications questions). A refund above policy no longer
    escalates here - it waits in the approval queue instead (see
    docs/decisions/0007-fewer-handoffs.md).
    """
    session = config["configurable"]["session"]

    if state["outcome"] == "no_context":
        return {"escalation_reason_code": "knowledge_gap", "escalation_priority": "P3"}

    if state["outcome"] == "clarified":
        # A clarifying question states no facts, so there is nothing to
        # ground - and "answers_question" would fail it by design.
        await record_step(
            session, run_id=state["run_id"], node="verify",
            output={"skipped": True, "reason": "clarifying question - no facts to check"},
        )
        return {"verify_passed": True}

    if settings.eval_ablation == "no_verify":
        # Stage 11 ablation: the deterministic escalation triggers above stay
        # (they're routing correctness, not groundedness) - only the LLM
        # grounded/answers_question/policy_safe check is skipped.
        await record_step(
            session, run_id=state["run_id"], node="verify",
            output={"skipped": True, "reason": "eval_ablation=no_verify"},
        )
        return {"verify_passed": True}

    await emit_progress(config, "verify", "Double-checking the answer")
    prompt = load_prompt(
        "verify",
        context=format_context(state["retrieved"]),
        tool_results=format_tool_results(state["tool_results"]),
        message=state["latest_message"],
        draft=state["draft"],
    )

    client = get_llm(LLMRole.verify)
    outcome = await client.ainvoke(prompt, structured=VerifyVerdict)
    verdict = outcome.structured

    passed = bool(verdict and verdict.grounded and verdict.answers_question and verdict.policy_safe)

    await record_step(
        session, run_id=state["run_id"], node="verify",
        model=f"{outcome.provider}:{outcome.model}",
        prompt=prompt,
        output={"passed": passed, "verdict": verdict.model_dump() if verdict else None},
        tokens_in=outcome.tokens_in,
        tokens_out=outcome.tokens_out,
        latency_ms=outcome.latency_ms,
    )

    if passed:
        return {"verify_passed": True}

    if state.get("verify_repairs", 0) < settings.max_verify_repairs:
        feedback = (
            f"Your previous draft failed review: grounded={verdict.grounded if verdict else '?'}, "
            f"answers_question={verdict.answers_question if verdict else '?'}, "
            f"policy_safe={verdict.policy_safe if verdict else '?'}. "
            f"What was wrong: {(verdict.problem if verdict else '') or 'not stated'}\n"
            f"The rejected draft was: {state['draft']}\n"
            "Fix it - stay strictly within the knowledge and tool results, "
            "and make sure you actually answer what was asked."
        )
        return {
            "verify_passed": False,
            "verify_repairs": state.get("verify_repairs", 0) + 1,
            "verify_feedback": feedback,
        }

    return {
        "verify_passed": False,
        "escalation_reason_code": "ungrounded_answer",
        "escalation_priority": "P3",
    }


def route_after_verify(state: AgentState) -> str:
    if state.get("escalation_reason_code"):
        return "escalate"
    if state.get("verify_passed") is False:
        return "answer"
    return "respond"
