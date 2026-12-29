import uuid
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from sqlalchemy import select

from app.core.auth import get_current_agent
from app.core.tickets import (
    ALLOWED_TRANSITIONS,
    InvalidTransition,
    close_quiet_tickets,
    transition_ticket,
)
from app.db.session import get_session
from app.main import app
from app.models import AgentRun, Conversation, Customer, Escalation, Refund, Ticket, Transaction

ALL_STATUSES = set(ALLOWED_TRANSITIONS.keys())


async def _make_ticket(session, status: str) -> Ticket:
    customer = Customer(full_name="Test Customer", email=f"{status}@example.com")
    session.add(customer)
    await session.flush()

    ticket = Ticket(
        reference=f"T-TEST-{status}",
        customer_id=customer.id,
        channel="web",
        status=status,
    )
    session.add(ticket)
    await session.flush()
    return ticket


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [(f, t) for f, allowed in ALLOWED_TRANSITIONS.items() for t in allowed],
)
async def test_legal_transition_succeeds(session, from_status, to_status):
    ticket = await _make_ticket(session, from_status)

    await transition_ticket(session, ticket, to_status, actor_type="system")

    assert ticket.status == to_status


@pytest.mark.parametrize(
    ("from_status", "to_status"),
    [
        (f, t)
        for f, allowed in ALLOWED_TRANSITIONS.items()
        for t in ALL_STATUSES - allowed - {f}
    ],
)
async def test_illegal_transition_raises(session, from_status, to_status):
    ticket = await _make_ticket(session, from_status)

    with pytest.raises(InvalidTransition):
        await transition_ticket(session, ticket, to_status, actor_type="system")

    # status must be unchanged after a rejected transition
    assert ticket.status == from_status


async def test_transition_records_ticket_event(session):
    ticket = await _make_ticket(session, "new")

    await transition_ticket(
        session, ticket, "ai_working", actor_type="ai", payload={"intent": "order_status"}
    )
    await session.flush()

    await session.refresh(ticket, attribute_names=["events"])
    events = ticket.events
    assert len(events) == 1
    assert events[0].from_status == "new"
    assert events[0].to_status == "ai_working"
    assert events[0].actor_type == "ai"
    assert events[0].payload == {"intent": "order_status"}


async def test_closed_is_terminal(session):
    ticket = await _make_ticket(session, "closed")

    assert ALLOWED_TRANSITIONS["closed"] == set()
    with pytest.raises(InvalidTransition):
        await transition_ticket(session, ticket, "ai_working", actor_type="system")


# ---------- closing quiet tickets ----------


async def _quiet_ticket(
    session, *, outcome: str = "answered", status: str = "ai_working", hours: float = 30,
    had_person: bool = False,
) -> Ticket:
    ref = uuid.uuid4().hex[:10]
    then = datetime.now(UTC) - timedelta(hours=hours)
    customer = Customer(full_name="Quiet Customer", email=f"{ref}@example.com")
    session.add(customer)
    await session.flush()
    conversation = Conversation(
        customer_id=customer.id, channel="web", external_thread_id=ref, last_message_at=then
    )
    session.add(conversation)
    await session.flush()
    ticket = Ticket(
        reference=f"T-{ref}", customer_id=customer.id, conversation_id=conversation.id,
        channel="web", status=status, created_at=then,
    )
    session.add(ticket)
    await session.flush()
    session.add(
        AgentRun(
            ticket_id=ticket.id, thread_id=f"ticket:{ticket.id}", trigger="inbound_message",
            outcome=outcome, finished_at=then + timedelta(seconds=8),
        )
    )
    if had_person:
        session.add(
            Escalation(
                ticket_id=ticket.id, reason_code="customer_requested_human", priority="P2",
                handoff_packet={}, status="returned_to_ai",
            )
        )
    await session.flush()
    return ticket


@pytest.mark.parametrize(
    ("kwargs", "resolution"),
    [
        ({}, "ai_resolved"),
        ({"outcome": "clarified"}, "abandoned"),  # the AI's question was never answered
        ({"had_person": True}, "human_resolved"),  # not "by the AI alone"
    ],
)
async def test_a_quiet_ticket_is_closed(session, kwargs, resolution):
    ticket = await _quiet_ticket(session, **kwargs)

    await close_quiet_tickets(session)

    assert (ticket.status, ticket.resolution) == ("closed", resolution)
    # Measured to the answer, not to when the silence was noticed a day later
    assert (ticket.resolved_at - ticket.created_at).total_seconds() == 8


@pytest.mark.parametrize(
    "kwargs",
    [
        {"hours": 2},  # may still write back
        {"status": "new"},  # never answered: must stay visible
        {"status": "escalated", "outcome": "escalated"},
        {"status": "human_working", "outcome": "escalated"},
        {"outcome": "failed"},
    ],
)
async def test_a_ticket_that_still_needs_someone_stays_open(session, kwargs):
    ticket = await _quiet_ticket(session, **kwargs)
    before = ticket.status

    await close_quiet_tickets(session)

    assert (ticket.status, ticket.resolution) == (before, None)


async def test_a_refund_waiting_for_approval_keeps_the_ticket_open(session):
    ticket = await _quiet_ticket(session)
    payment = (await session.execute(select(Transaction).limit(1))).scalar_one()
    session.add(
        Refund(
            transaction_id=payment.id, ticket_id=ticket.id, amount=100, reason="x",
            requested_by_type="ai",
            status="requested",
        )
    )
    await session.flush()

    await close_quiet_tickets(session)

    assert ticket.status == "ai_working"


async def test_metrics_count_who_really_finished_a_ticket(session):
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_agent] = lambda: None
    transport = httpx.ASGITransport(app=app)

    async def handed_over(client) -> int:
        data = (await client.get("/api/admin/metrics/overview?range=3")).json()
        return round((data["escalation_rate"] or 0) * data["total_tickets"])

    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            before = await handed_over(client)
            await _quiet_ticket(session)
            await _quiet_ticket(session, had_person=True)
            await close_quiet_tickets(session)
            data = (await client.get("/api/admin/metrics/overview?range=3")).json()
            after = await handed_over(client)
    finally:
        app.dependency_overrides.clear()

    assert data["ai_resolution_rate"] is not None
    assert after == before + 1  # still counted, though the ticket is closed now
