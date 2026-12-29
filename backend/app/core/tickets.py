"""Ticket status transitions, validated in code.

The LLM may request a transition via a tool call; it never writes tickets.status
directly. This module is the single place that decides whether a transition is
legal, so the model cannot invent a status the rest of the system doesn't know
how to handle.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.db.session import async_session_factory
from app.logging import get_logger
from app.models import AgentRun, Conversation, Escalation, Refund, Ticket, TicketEvent

logger = get_logger(__name__)

# new -> ai_working -> ai_resolved -> closed
#                   -> awaiting_customer -> ai_working
#                   -> escalated -> human_working -> human_resolved -> closed
#                                                  -> ai_working  (returned to AI)
#                                -> ai_working  (returned without being claimed)
# any -> closed (timeout / customer abandon)
# any (closed excepted) -> reopened -> ai_working
ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    "new": {"ai_working", "escalated", "closed"},
    "ai_working": {"ai_resolved", "awaiting_customer", "escalated", "closed"},
    "awaiting_customer": {"ai_working", "escalated", "closed"},
    "ai_resolved": {"closed", "reopened"},
    "escalated": {"human_working", "ai_working", "closed"},
    "human_working": {"human_resolved", "ai_working", "closed"},
    "human_resolved": {"closed", "reopened"},
    "reopened": {"ai_working", "escalated", "closed"},
    "closed": set(),
}


class InvalidTransition(ValueError):
    def __init__(self, from_status: str, to_status: str):
        super().__init__(f"cannot transition ticket from {from_status!r} to {to_status!r}")
        self.from_status = from_status
        self.to_status = to_status


async def transition_ticket(
    session: AsyncSession,
    ticket: Ticket,
    to_status: str,
    *,
    actor_type: str,
    actor_id: str | None = None,
    payload: dict | None = None,
) -> Ticket:
    """Validate and apply a status transition, recording the audit event.

    Raises InvalidTransition rather than silently writing an illegal status.
    Does not commit - caller controls the transaction boundary.
    """
    from_status = ticket.status
    allowed = ALLOWED_TRANSITIONS.get(from_status, set())
    if to_status not in allowed:
        raise InvalidTransition(from_status, to_status)

    ticket.status = to_status
    ticket.updated_at = datetime.now(UTC)
    if to_status == "ai_resolved" and ticket.resolved_at is None:
        ticket.resolved_at = datetime.now(UTC)
    if to_status == "human_resolved" and ticket.resolved_at is None:
        ticket.resolved_at = datetime.now(UTC)

    session.add(
        TicketEvent(
            ticket_id=ticket.id,
            event_type="status_changed",
            actor_type=actor_type,
            actor_id=actor_id,
            from_status=from_status,
            to_status=to_status,
            payload=payload or {},
        )
    )
    return ticket


async def close_quiet_tickets(session: AsyncSession, *, now: datetime | None = None) -> int:
    """Closes tickets the AI answered once the customer has been quiet for
    settings.conversation_idle_hours. From then on a new message opens a new
    ticket anyway (core/conversation.py). Without this no AI ticket ever ends,
    and "resolved by the AI" can't be counted.

    Nobody presses "solved" in a chat, so silence after an answer is taken as
    solved. Silence after the AI asked a question is not: that one is abandoned.
    A ticket a person worked on counts as theirs, even if the AI wrote the last
    reply. Tickets with a person or with a refund waiting for approval stay open.
    Does not commit.
    """
    now = now or datetime.now(UTC)
    last_run = (
        select(AgentRun.id)
        .where(AgentRun.ticket_id == Ticket.id)
        .order_by(AgentRun.id.desc())
        .limit(1)
        .correlate(Ticket)
        .scalar_subquery()
    )
    rows = (
        await session.execute(
            select(
                Ticket, Conversation, AgentRun,
                exists().where(Escalation.ticket_id == Ticket.id).label("had_person"),
            )
            .join(Conversation, Conversation.id == Ticket.conversation_id)
            .join(AgentRun, AgentRun.id == last_run)
            .where(
                Ticket.status == "ai_working",
                AgentRun.outcome.in_(("answered", "clarified")),
                Conversation.last_message_at
                < now - timedelta(hours=settings.conversation_idle_hours),
                ~exists().where(Refund.ticket_id == Ticket.id, Refund.status == "requested"),
            )
            .with_for_update(of=Ticket, skip_locked=True)
        )
    ).all()
    for ticket, conversation, run, had_person in rows:
        answered = run.outcome == "answered"
        # When the answer went out, not when this job noticed the silence
        ticket.resolved_at = run.finished_at or now
        if answered and not had_person:
            await transition_ticket(session, ticket, "ai_resolved", actor_type="system")
        await transition_ticket(
            session, ticket, "closed", actor_type="system",
            payload={"reason": "customer went quiet"},
        )
        if not answered:
            ticket.resolution = "abandoned"
        else:
            ticket.resolution = "human_resolved" if had_person else "ai_resolved"
        conversation.status = "closed"
        conversation.closed_at = now
    return len(rows)


async def close_quiet_tickets_job(ctx: dict) -> int:
    """arq cron entrypoint."""
    async with async_session_factory() as session:
        closed = await close_quiet_tickets(session)
        await session.commit()
    if closed:
        logger.info("quiet_tickets_closed", tickets=closed)
    return closed
