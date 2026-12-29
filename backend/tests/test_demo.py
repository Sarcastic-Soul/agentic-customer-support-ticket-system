"""The /demo page's endpoints: real sample orders, and only your own trace.

Needs the seeded data (`make seed`), like the retrieval tests.
"""

import re
import uuid
from decimal import Decimal

import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.core.tickets import transition_ticket
from app.db.session import get_session
from app.ingress.pipeline import ingest_message
from app.main import create_app
from app.models import (
    AgentRun,
    AgentStep,
    Conversation,
    Customer,
    Escalation,
    Order,
    Refund,
    Ticket,
    ToolCall,
    Transaction,
)

PATHS = [
    ("GET", "/api/demo/customers"),
    ("GET", "/api/demo/trace"),
    ("POST", "/api/demo/new-conversation"),
]


@pytest_asyncio.fixture
async def client(session):
    app = create_app()
    app.dependency_overrides[get_session] = lambda: session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


async def _write_in(session, email: str, text: str = "hello") -> Ticket:
    """A customer's first message, as the web chat would send it."""
    message = await ingest_message(
        session, channel="web", external_thread_id=email, sender_external_id=email,
        text=text, external_message_id=str(uuid.uuid4()), raw_payload={},
    )
    await session.flush()
    return (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id == message.conversation_id)
        )
    ).scalar_one()


async def _add_run(session, ticket: Ticket, tool_name: str) -> None:
    run = AgentRun(ticket_id=ticket.id, thread_id=f"ticket:{ticket.id}", trigger="inbound_message")
    session.add(run)
    await session.flush()
    step = AgentStep(run_id=run.id, ordinal=1, node="specialist", agent="orders")
    session.add(step)
    await session.flush()
    session.add(ToolCall(
        step_id=step.id, ticket_id=ticket.id, tool_name=tool_name, arguments={},
        authorized=False, deny_reason="return_window_closed",
    ))
    await session.flush()


def _new_email() -> str:
    return f"{uuid.uuid4()}@example.com"


async def _login(client, email: str) -> None:
    assert (await client.post("/api/customer/login", json={"email": email})).status_code == 200


async def test_sample_customers_use_orders_that_exist(client, session):
    customers = (await client.get("/api/demo/customers")).json()
    assert [c["name"].split()[0] for c in customers] == ["Rohan", "Meera", "Vikram", "Ananya"]

    owner = dict((
        await session.execute(
            select(Order.order_number, Customer.email).join(
                Customer, Order.customer_id == Customer.id
            )
        )
    ).all())
    for customer in customers:
        assert 2 <= len(customer["messages"]) <= 3
        for message in customer["messages"]:
            for number in re.findall(r"ORD-\d+", message["text"]):
                own = owner[number] == customer["email"]
                assert own is (message["label"] != "Someone else's order")
        # picking one signs in as that seeded customer, not a new one
        login = await client.post("/api/customer/login", json={"email": customer["email"]})
        assert login.json()["created"] is False


async def test_no_sample_customers_before_seeding(client, session, monkeypatch):
    monkeypatch.setattr("app.api.demo.SAMPLES", {_new_email(): lambda *a, **k: ("", [])})
    assert (await client.get("/api/demo/customers")).json() == []


async def test_used_up_orders_are_not_suggested(client, session):
    """After the double charge is gone, nobody is told to complain about it."""
    before = (await client.get("/api/demo/customers")).json()[0]
    assert before["messages"][0]["label"] == "Charged twice"

    number = re.search(r"ORD-\d+", before["messages"][0]["text"]).group()
    payment = (
        await session.execute(
            select(Transaction)
            .join(Order, Transaction.order_id == Order.id)
            .where(Order.order_number == number, Transaction.type == "payment")
            .limit(1)
        )
    ).scalar_one()
    payment.status = "refunded"
    await session.flush()

    after = (await client.get("/api/demo/customers")).json()[0]
    assert "Charged twice" not in [m["label"] for m in after["messages"]]


async def test_trace_and_restart_need_a_signed_in_customer(client):
    assert (await client.get("/api/demo/trace", params={"customer_id": 1})).status_code == 401
    assert (await client.post("/api/demo/new-conversation")).status_code == 401


async def test_trace_shows_only_the_signed_in_customers_runs(client, session):
    mine, theirs = _new_email(), _new_email()
    my_ticket = await _write_in(session, mine)
    their_ticket = await _write_in(session, theirs)
    await _add_run(session, my_ticket, "get_order")
    await _add_run(session, their_ticket, "get_refund_status")

    await _login(client, mine)
    # ids in the query string are ignored
    trace = (await client.get("/api/demo/trace", params={
        "customer_id": their_ticket.customer_id, "ticket_id": their_ticket.id,
    })).json()
    assert trace["ticket_reference"] == my_ticket.reference
    calls = [tc for run in trace["runs"] for step in run["steps"] for tc in step["tool_calls"]]
    assert [tc["tool_name"] for tc in calls] == ["get_order"]
    assert calls[0]["authorized"] is False
    assert calls[0]["deny_reason"] == "return_window_closed"


async def test_trace_is_empty_before_the_first_message(client):
    await _login(client, _new_email())
    assert (await client.get("/api/demo/trace")).json() == {
        "ticket_reference": None, "ticket_status": None, "handoff": None, "refunds": [], "runs": [],
    }


async def test_trace_shows_the_handoff_and_the_waiting_refund(client, session):
    email = _new_email()
    ticket = await _write_in(session, email)
    ticket.status = "escalated"
    payment, number = (
        await session.execute(
            select(Transaction, Order.order_number)
            .join(Order, Transaction.order_id == Order.id)
            .where(Transaction.type == "payment")
            .limit(1)
        )
    ).one()
    session.add_all([
        Escalation(
            ticket_id=ticket.id, reason_code="customer_requested_human",
            reason_detail="The customer asked for a person.", priority="P2", handoff_packet={},
        ),
        Refund(
            transaction_id=payment.id, ticket_id=ticket.id, amount=Decimal("4200.00"),
            reason="charged twice", status="requested", requested_by_type="ai",
        ),
    ])
    await session.flush()

    await _login(client, email)
    trace = (await client.get("/api/demo/trace")).json()
    assert trace["ticket_status"] == "escalated"
    assert trace["handoff"] == {
        "reason_code": "customer_requested_human",
        "reason_detail": "The customer asked for a person.", "status": "queued",
    }
    assert trace["refunds"] == [
        {"amount": "4200.00", "order_number": number, "status": "requested"}
    ]


async def test_new_conversation_closes_only_your_own_chat(client, session):
    mine, theirs = _new_email(), _new_email()
    my_ticket = await _write_in(session, mine)
    their_ticket = await _write_in(session, theirs)
    for ticket in (my_ticket, their_ticket):
        await transition_ticket(session, ticket, "escalated", actor_type="ai")
        session.add(Escalation(
            ticket_id=ticket.id, reason_code="customer_requested_human", priority="P2",
            handoff_packet={},
        ))
    await session.flush()

    await _login(client, mine)
    assert (await client.post("/api/demo/new-conversation")).status_code == 204
    # a second click has nothing left to close
    assert (await client.post("/api/demo/new-conversation")).status_code == 204

    status = dict((await session.execute(
        select(Ticket.id, Escalation.status).join(Escalation, Escalation.ticket_id == Ticket.id)
        .where(Ticket.id.in_([my_ticket.id, their_ticket.id]))
    )).all())
    assert status == {my_ticket.id: "resolved", their_ticket.id: "queued"}
    assert (my_ticket.status, their_ticket.status) == ("closed", "escalated")
    assert (await client.get("/api/demo/trace")).json()["runs"] == []

    again = await _write_in(session, mine, "a new question")
    assert again.id != my_ticket.id
    conversation = await session.get(Conversation, my_ticket.conversation_id)
    assert conversation.status == "closed"


async def test_demo_endpoints_exist_only_in_dev(monkeypatch):
    monkeypatch.setattr("app.config.settings.env", "prod")
    transport = ASGITransport(app=create_app())
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        for method, path in PATHS:
            assert (await client.request(method, path)).status_code == 404
