from datetime import UTC, datetime
from decimal import Decimal

from langchain_core.runnables import RunnableConfig
from sqlalchemy import select

from app.agent.state import AgentState
from app.channels.base import Channel, format_for_style
from app.channels.registry import get_adapter
from app.core.outbound import queue_message
from app.core.tickets import transition_ticket
from app.llm.pricing import estimate_cost_usd
from app.models import AgentRun, AgentStep, Ticket


async def respond_node(state: AgentState, config: RunnableConfig) -> dict:
    """Queues the reply, advances the ticket and finalizes the agent_runs
    row. The last node in the graph.
    """
    session = config["configurable"]["session"]

    adapter = get_adapter(Channel(state["channel"]))
    text = format_for_style(state["draft"], adapter.style())

    # Only queued here. The caller (app/agent/run.py) commits and then sends,
    # so a customer is never told about something that was not saved.
    await queue_message(
        session, conversation_id=state["conversation_id"], channel=state["channel"],
        role="assistant", text=text,
    )

    ticket = await session.get(Ticket, state["ticket_id"])
    if ticket is not None:
        if ticket.status == "new":
            await transition_ticket(session, ticket, "ai_working", actor_type="ai")
        ticket.ai_turns += 1
        ticket.intent = state["intent"]
        if ticket.first_response_at is None:
            ticket.first_response_at = datetime.now(UTC)

    run = await session.get(AgentRun, state["run_id"])
    if run is not None:
        run.outcome = state["outcome"]
        run.intent = state["intent"]
        run.confidence = state["intent_confidence"]
        run.finished_at = datetime.now(UTC)

        steps = (
            await session.execute(select(AgentStep).where(AgentStep.run_id == state["run_id"]))
        ).scalars().all()
        run.total_tokens_in = sum(s.tokens_in or 0 for s in steps)
        run.total_tokens_out = sum(s.tokens_out or 0 for s in steps)
        run.est_cost_usd = sum(
            (
                estimate_cost_usd(s.model.split(":", 1)[1], s.tokens_in or 0, s.tokens_out or 0)
                for s in steps
                if s.model
            ),
            Decimal(0),
        )
        run.latency_ms = sum(s.latency_ms or 0 for s in steps)

    await session.flush()
    return {}
