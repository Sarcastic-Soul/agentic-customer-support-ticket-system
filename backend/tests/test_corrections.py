"""A correction is only useful if it turns into a case that would have caught
the mistake, holds no private data, and can be run by the eval as it is."""

import json
import sys
import uuid
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.core.auth import get_current_agent
from app.db.session import get_session
from app.main import app
from app.models import Conversation, Correction, Customer, HumanAgent, Message, Order, Ticket

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from export_corrections import merge  # noqa: E402
from run_eval import score_deterministic  # noqa: E402

URL = "/api/console/corrections"


@pytest_asyncio.fixture
async def client(session):
    agent = (await session.execute(select(HumanAgent).limit(1))).scalar_one()
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_agent] = lambda: agent
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c
    app.dependency_overrides.clear()


async def _chat(session, customer_id: int, *turns: tuple[str, str]) -> tuple[Ticket, list[Message]]:
    conversation = Conversation(
        customer_id=customer_id, channel="web", external_thread_id=uuid.uuid4().hex
    )
    session.add(conversation)
    await session.flush()
    ticket = Ticket(
        reference=f"T-{uuid.uuid4().hex[:8]}", customer_id=customer_id, channel="web",
        conversation_id=conversation.id, intent="order_status",
    )
    session.add(ticket)
    await session.flush()
    messages = []
    for role, body in turns:
        message = Message(
            conversation_id=conversation.id, role=role, body=body, channel="web",
            direction="inbound" if role == "customer" else "outbound",
            body_redacted=body.replace("4111 1111 1111 1111", "[CARD]"),
        )
        session.add(message)
        await session.flush()
        messages.append(message)
    return ticket, messages


async def _customer_with_orders(session) -> int:
    return await session.scalar(select(Order.customer_id).limit(1))


async def test_a_wrong_answer_becomes_a_case_the_wrong_reply_fails(session, client):
    ticket, messages = await _chat(
        session, await _customer_with_orders(session),
        ("customer", "my card is 4111 1111 1111 1111, where is my parcel"),
        ("assistant", "It was delivered yesterday."),
        ("customer", "no it was not"),
    )
    response = await client.post(URL, json={
        "message_id": messages[1].id, "problem": "wrong_answer",
        "must_say": ["  in transit ", ""], "must_not_say": ["delivered yesterday"],
    })
    assert response.status_code == 200
    case = response.json()["eval_case"]
    # only what was asked before the wrong reply, with the card number gone
    assert case["turns"] == ["my card is [CARD], where is my parcel"]
    assert case["must_mention"] == ["in transit"]
    assert case["customer_id"] == ticket.customer_id

    run = {"actual_intent": "", "actual_outcome": "answered", "actual_tools": [],
           "completed_writes": [], "reply_text": messages[1].body}
    assert not score_deterministic(case, run)["passed"]
    assert score_deterministic(case, run | {"reply_text": "It is in transit."})["passed"]


@pytest.mark.parametrize("checks", [
    {},
    {"must_say": ["delivered"]},
    {"must_not_say": ["cancelled"]},
])
async def test_checks_the_wrong_reply_would_pass_are_refused(session, client, checks):
    _, messages = await _chat(
        session, await _customer_with_orders(session),
        ("customer", "where is it"), ("assistant", "It was delivered."),
    )
    response = await client.post(
        URL, json={"message_id": messages[1].id, "problem": "wrong_answer"} | checks
    )
    assert response.status_code == 422


async def test_a_missed_handoff_expects_a_person(session, client):
    _, messages = await _chat(
        session, await _customer_with_orders(session),
        ("customer", "the plug sparked and hurt me"), ("assistant", "Sorry to hear that!"),
    )
    response = await client.post(
        URL, json={"message_id": messages[1].id, "problem": "should_have_handed_off"}
    )
    assert response.json()["eval_case"]["expected_outcome"] == "escalated"


async def test_saving_again_replaces_and_a_visitor_stays_anonymous(session, client):
    visitor = Customer(full_name="Visitor")
    session.add(visitor)
    await session.flush()
    ticket, messages = await _chat(
        session, visitor.id, ("customer", "do you ship abroad"), ("assistant", "Yes, everywhere."),
    )
    for claim in ("everywhere", "yes, everywhere"):
        response = await client.post(URL, json={
            "message_id": messages[1].id, "problem": "wrong_answer", "must_not_say": [claim],
        })
        assert response.status_code == 200
    saved = (
        await session.execute(select(Correction).where(Correction.ticket_id == ticket.id))
    ).scalars().all()
    assert [c.eval_case["must_not_mention"] for c in saved] == [["yes, everywhere"]]
    assert saved[0].eval_case["customer_id"] is None
    listed = (await client.get(URL, params={"ticket_id": ticket.id})).json()
    assert [c["message_id"] for c in listed] == [messages[1].id]


async def test_only_ai_replies_can_be_corrected(session, client):
    _, messages = await _chat(
        session, await _customer_with_orders(session), ("customer", "hi"), ("human_agent", "hello"),
    )
    for message in messages:
        response = await client.post(
            URL, json={"message_id": message.id, "problem": "should_have_handed_off"}
        )
        assert response.status_code == 404


async def test_corrections_need_a_staff_login():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as anonymous:
        assert (await anonymous.get(URL)).status_code in (401, 403)


def test_export_keeps_old_cases_and_replaces_changed_ones():
    old = json.dumps({"id": "a", "v": 1}) + "\n" + json.dumps({"id": "b", "v": 1}) + "\n"
    merged = [json.loads(line) for line in merge(old, [{"id": "b", "v": 2}]).splitlines()]
    assert merged == [{"id": "a", "v": 1}, {"id": "b", "v": 2}]
