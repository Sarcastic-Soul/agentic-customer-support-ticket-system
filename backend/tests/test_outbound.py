"""Replies are saved before they are sent, sent once, and never lost; and one
conversation only ever has one run going."""

import asyncio
import uuid
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

from app.agent.nodes.prepare import prepare_node
from app.agent.run import run_agent
from app.channels.base import DeliveryReceipt
from app.core.locks import conversation_lock
from app.core.outbound import PENDING, deliver_pending, queue_message
from app.ingress.pipeline import ingest_message
from app.models import AgentRun, Message, Ticket
from app.workers.tasks import handle_message


@pytest.fixture
def adapter(monkeypatch):
    fake = AsyncMock()
    fake.channel = "web"
    fake.send.return_value = DeliveryReceipt(ok=True)
    monkeypatch.setattr("app.core.outbound.get_adapter", lambda channel: fake)
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")
    return fake


async def _inbound(session, text="hello there", thread=None):
    thread = thread or str(uuid.uuid4())
    message = await ingest_message(
        session, channel="web", external_thread_id=thread, sender_external_id=thread,
        text=text, external_message_id=str(uuid.uuid4()), raw_payload={},
    )
    await session.flush()
    return message, thread


async def _outbound(session, conversation_id):
    return (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conversation_id, Message.direction == "outbound")
            .order_by(Message.id)
        )
    ).scalars().all()


async def test_nothing_is_sent_before_the_run_is_saved(session, adapter, monkeypatch):
    events = []

    async def commit():
        events.append("save")
        await session.flush()

    async def send(reply):
        events.append("send")
        return DeliveryReceipt(ok=True)

    adapter.send.side_effect = send
    # both ways a run can talk to the customer: a reply and a handoff note
    for text in ("hello there", "I want to talk to a human please"):
        message, thread = await _inbound(session, text)
        ticket = (
            await session.execute(
                select(Ticket).where(Ticket.conversation_id == message.conversation_id)
            )
        ).scalar_one()
        events.clear()
        with monkeypatch.context() as m:
            m.setattr(session, "commit", commit)
            await run_agent(
                session, ticket_id=ticket.id, conversation_id=message.conversation_id,
                customer_id=ticket.customer_id, channel="web", external_thread_id=thread,
                message_id=message.id, latest_message=message.body,
            )
        assert events.count("send") == 1 and events[0] == "save", text


async def test_a_failed_send_stays_pending_and_the_next_try_sends_it(session, adapter):
    message, _ = await _inbound(session)
    conversation_id = message.conversation_id
    for text in ("first", "second"):
        await queue_message(
            session, conversation_id=conversation_id, channel="web", role="assistant", text=text
        )

    adapter.send.side_effect = [ConnectionError("redis down"), DeliveryReceipt(ok=True)]
    await deliver_pending(session, conversation_id, owns_session=False)
    assert [m.delivery_status for m in await _outbound(session, conversation_id)] == [
        PENDING, "sent",
    ]

    adapter.send.reset_mock(side_effect=True)
    await deliver_pending(session, conversation_id, owns_session=False)
    await deliver_pending(session, conversation_id, owns_session=False)
    assert [c.args[0].text for c in adapter.send.call_args_list] == ["first"]


async def test_a_repeated_job_does_not_answer_twice(session, adapter):
    message, _ = await _inbound(session)
    await handle_message({}, message.id, session=session)
    await handle_message({}, message.id, session=session)

    assert len(await _outbound(session, message.conversation_id)) == 1
    runs = (
        await session.execute(select(AgentRun).where(AgentRun.message_id == message.id))
    ).scalars().all()
    assert len(runs) == 1
    assert adapter.send.await_count == 1


async def test_history_leaves_out_messages_sent_after_the_one_being_answered(session):
    first, thread = await _inbound(session, "first question")
    second, _ = await _inbound(session, "second question", thread)
    await _inbound(session, "third question", thread)
    ticket = (
        await session.execute(select(Ticket).where(Ticket.conversation_id == first.conversation_id))
    ).scalar_one()
    run = AgentRun(
        ticket_id=ticket.id, message_id=second.id, thread_id="t", trigger="inbound_message"
    )
    session.add(run)
    await session.flush()

    result = await prepare_node(
        {"conversation_id": first.conversation_id, "ticket_id": ticket.id, "run_id": run.id},
        {"configurable": {"session": session}},
    )
    assert [m["body"] for m in result["history"]] == ["first question"]


async def test_one_run_per_conversation_but_others_carry_on():
    base = uuid.uuid4().int % 10**9
    running, most_at_once, order = set(), {}, []

    async def work(conversation, name):
        async with conversation_lock(conversation):
            running.add(name)
            same = [n for n in running if n[0] == name[0]]
            most_at_once[name[0]] = max(most_at_once.get(name[0], 0), len(same))
            most_at_once["all"] = max(most_at_once.get("all", 0), len(running))
            await asyncio.sleep(0.3)
            running.discard(name)
            order.append(name)

    await asyncio.wait_for(
        asyncio.gather(work(base, "a1"), work(base, "a2"), work(base + 1, "b1")), timeout=10
    )
    assert most_at_once["a"] == 1
    assert most_at_once["all"] == 2
    assert len(order) == 3

    # and a run that blows up lets the next one in
    with pytest.raises(RuntimeError):
        async with conversation_lock(base):
            raise RuntimeError("boom")
    async with asyncio.timeout(2), conversation_lock(base):
        pass
