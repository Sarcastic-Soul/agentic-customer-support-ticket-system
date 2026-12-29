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


async def _make_ticket(session) -> Ticket:
    customer = Customer(full_name="Test Customer", email="tickets@example.com")
    session.add(customer)
    await session.flush()
    ticket = Ticket(reference="T-TEST", customer_id=customer.id, channel="web", status="new")
    session.add(ticket)
    await session.flush()
    return ticket


async def test_only_the_listed_status_changes_are_allowed(session):
    assert ALLOWED_TRANSITIONS["closed"] == set()
    ticket = await _make_ticket(session)
    for start, allowed in ALLOWED_TRANSITIONS.items():
        for end in set(ALLOWED_TRANSITIONS) - {start}:
            ticket.status, ticket.resolved_at = start, None
            if end in allowed:
                await transition_ticket(session, ticket, end, actor_type="system")
                assert ticket.status == end
                assert bool(ticket.resolved_at) is (end in ("ai_resolved", "human_resolved"))
            else:
                with pytest.raises(InvalidTransition):
                    await transition_ticket(session, ticket, end, actor_type="system")
                assert ticket.status == start


async def test_a_status_change_is_recorded(session):
    ticket = await _make_ticket(session)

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


async def test_a_quiet_ticket_is_closed(session):
    tickets = [
        (await _quiet_ticket(session), "ai_resolved"),
        # the AI's question was never answered
        (await _quiet_ticket(session, outcome="clarified"), "abandoned"),
        # not "by the AI alone"
        (await _quiet_ticket(session, had_person=True), "human_resolved"),
    ]
    await close_quiet_tickets(session)
    for ticket, resolution in tickets:
        assert (ticket.status, ticket.resolution) == ("closed", resolution)
        # Measured to the answer, not to when the silence was noticed a day later
        assert (ticket.resolved_at - ticket.created_at).total_seconds() == 8


async def test_a_ticket_that_still_needs_someone_stays_open(session):
    tickets = [
        await _quiet_ticket(session, **kwargs)
        for kwargs in (
            {"hours": 2},  # may still write back
            {"status": "new"},  # never answered: must stay visible
            {"status": "escalated", "outcome": "escalated"},
            {"status": "human_working", "outcome": "escalated"},
            {"outcome": "failed"},
            {},  # given a refund that waits for approval, below
        )
    ]
    payment = (await session.execute(select(Transaction).limit(1))).scalar_one()
    session.add(Refund(
        transaction_id=payment.id, ticket_id=tickets[-1].id, amount=100, reason="x",
        requested_by_type="ai", status="requested",
    ))
    await session.flush()
    before = [t.status for t in tickets]

    await close_quiet_tickets(session)

    assert [t.status for t in tickets] == before
    assert not any(t.resolution for t in tickets)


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
