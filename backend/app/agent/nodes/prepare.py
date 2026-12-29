from langchain_core.runnables import RunnableConfig
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.state import AgentState, HistoryMessage
from app.models import AgentRun, Message, Ticket
from app.policy.triggers import check_hard_triggers

HISTORY_LIMIT = 10
SPEAKERS = {"customer": "customer", "assistant": "assistant", "human_agent": "support person"}


async def load_history(
    session: AsyncSession, conversation_id: int, *, answering: int | None
) -> list[HistoryMessage]:
    """The last few messages, without the one being answered: that is already
    in `latest_message`. It is not always the newest one: if the customer sent
    more while an earlier run was going, those get their own runs and must not
    leak into this one.
    """
    query = select(Message).where(
        Message.conversation_id == conversation_id, Message.role.in_(SPEAKERS)
    )
    if answering is not None:
        query = query.where(
            Message.id != answering, or_(Message.role != "customer", Message.id < answering)
        )
    result = await session.execute(
        query.order_by(Message.created_at.desc(), Message.id.desc()).limit(HISTORY_LIMIT)
    )
    # body_redacted is only ever set on customer messages (see
    # app/ingress/pipeline.py), everything else falls back to body
    return [
        {"role": SPEAKERS[m.role], "body": m.body_redacted or m.body}
        for m in reversed(result.scalars().all())
    ]


async def prepare_node(state: AgentState, config: RunnableConfig) -> dict:
    """Loads recent conversation history and the ticket's current ai_turns
    count. Identity (ticket_id, customer_id, conversation_id) is already set
    by the caller before the graph runs - this node never touches it, only
    reads context.
    """
    session = config["configurable"]["session"]

    run = await session.get(AgentRun, state["run_id"])
    message_id = run.message_id if run is not None else None
    person_trigger = None
    if message_id is not None and not state.get("human_note"):
        # The "bring in a person" rules read the original text: redaction can
        # hide the very words they look for. They are plain code, so only the
        # result goes into the state, never the text itself.
        original = await session.get(Message, message_id)
        person_trigger = check_hard_triggers(original.body) if original is not None else None
    history = await load_history(session, state["conversation_id"], answering=message_id)

    ticket = await session.get(Ticket, state["ticket_id"])
    ai_turns = ticket.ai_turns if ticket is not None else 0

    return {"history": history, "ai_turns": ai_turns, "person_trigger": person_trigger}
