from datetime import UTC, datetime

from langchain_core.runnables import RunnableConfig

from app.agent.state import AgentState
from app.agent.steps import finish_run
from app.channels.base import Channel, format_for_style
from app.channels.registry import get_adapter
from app.core.outbound import queue_message
from app.core.tickets import transition_ticket
from app.models import Ticket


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

    await finish_run(session, state, outcome=state["outcome"])
    await session.flush()
    return {}
