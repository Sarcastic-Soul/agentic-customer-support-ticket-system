from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt
from sqlalchemy import select

from app.agent.escalation import build_handoff_packet, handoff_reply
from app.agent.nodes.prepare import load_history
from app.agent.state import AgentState
from app.agent.steps import finish_run, record_step
from app.core.outbound import queue_message
from app.core.tickets import transition_ticket
from app.models import Customer, Escalation, Message, Ticket


async def escalate_node(state: AgentState, config: RunnableConfig) -> dict:
    """Puts the ticket in the team's queue with everything they need, and tells
    the customer. The pause is a node of its own (wait_for_person_node below):
    LangGraph resumes a paused node by running it again from the top, so
    anything done in the same node as the interrupt() would be done twice.
    """
    session = config["configurable"]["session"]

    ticket = await session.get(Ticket, state["ticket_id"])
    customer = await session.get(Customer, state["customer_id"])
    packet = await build_handoff_packet(state, ticket=ticket, customer=customer)

    session.add(
        Escalation(
            ticket_id=ticket.id,
            reason_code=state["escalation_reason_code"],
            reason_detail=packet["reason_detail"],
            priority=state["escalation_priority"],
            handoff_packet=packet,
            required_skill=packet["required_skill"],
        )
    )
    await transition_ticket(
        session, ticket, "escalated", actor_type="ai",
        payload={"reason_code": state["escalation_reason_code"]},
    )
    ticket.ai_turns += 1
    ticket.intent = state["intent"]

    await record_step(
        session, run_id=state["run_id"], node="escalate",
        output={
            "reason_code": state["escalation_reason_code"],
            "reason": packet["reason_detail"],
            "priority": state["escalation_priority"],
        },
    )
    await finish_run(session, state, outcome="escalated")

    await queue_message(
        session, conversation_id=state["conversation_id"], channel=state["channel"],
        role="assistant",
        text=handoff_reply(state["escalation_reason_code"], ticket.reference),
    )
    return {"outcome": "escalated"}


async def wait_for_person_node(state: AgentState, config: RunnableConfig) -> dict:
    """Pauses until someone hands the ticket back from the console. If they
    resolve it themselves the thread just stays paused, which costs nothing.
    """
    decision = interrupt({"type": "escalation", "ticket_id": state["ticket_id"]})
    if not (isinstance(decision, dict) and decision.get("action") == "return_to_ai"):
        return {}

    session = config["configurable"]["session"]
    # Read again: the customer and the person may both have written since
    latest = await last_customer_message(session, state["conversation_id"])
    ticket = await session.get(Ticket, state["ticket_id"])
    ticket.ai_turns = 0  # a person has looked at it, so the AI gets its full number of tries
    return {
        "human_note": decision.get("note"),
        "history": await load_history(
            session, state["conversation_id"], answering=latest.id if latest else None
        ),
        "latest_message": (
            (latest.body_redacted or latest.body) if latest else state["latest_message"]
        ),
        "clarifications": 0,
        "escalation_reason_code": None,
        "escalation_priority": None,
        "verify_repairs": 0,
        "verify_passed": None,
        "outcome": None,
    }


async def last_customer_message(session, conversation_id: int) -> Message | None:
    return (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id, Message.role == "customer")
            .order_by(Message.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


def route_after_wait(state: AgentState) -> str:
    # Handed back with a note -> the AI writes a new reply using it and what
    # was already found (no repeated tool calls: the person has dealt with
    # whatever needed them). Anything else ends the run here.
    return "answer" if state.get("outcome") is None else "end"
