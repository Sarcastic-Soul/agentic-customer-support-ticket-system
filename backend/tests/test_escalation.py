"""Handing a ticket to a person and back, against the real graph and its saved
checkpoints. Only the model is fake (LLM_PROVIDER=stub)."""

import httpx
import pytest_asyncio
from sqlalchemy import select

from app.core.auth import get_current_agent
from app.db.session import get_session
from app.ingress.pipeline import ingest_message
from app.main import app
from app.models import AgentRun, AgentStep, Escalation, HumanAgent, Message, Ticket
from app.workers import tasks
from app.workers.tasks import handle_message


@pytest_asyncio.fixture
async def console(session, monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")
    agent = (await session.execute(select(HumanAgent).limit(1))).scalar_one()
    app.dependency_overrides[get_session] = lambda: session
    app.dependency_overrides[get_current_agent] = lambda: agent
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://test/api/console/escalations"
    ) as c:
        yield c
    app.dependency_overrides.clear()


async def _say(session, thread: str, text: str) -> Ticket:
    count = len(await _replies(session, thread)) + 1
    message = await ingest_message(
        session, channel="web", external_thread_id=thread, sender_external_id=thread,
        text=text, external_message_id=f"{thread}-{count}-{text[:9]}", raw_payload={},
    )
    await handle_message({}, message.id, session=session)
    await session.commit()
    return (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id == message.conversation_id)
        )
    ).scalar_one()


async def _replies(session, thread: str) -> list[Message]:
    return (
        await session.execute(
            select(Message)
            .join(Message.conversation)
            .where(
                Message.direction == "outbound",
                Message.conversation.has(external_thread_id=thread),
            )
            .order_by(Message.id)
        )
    ).scalars().all()


async def _escalations(session, ticket: Ticket) -> list[Escalation]:
    return (
        await session.execute(
            select(Escalation).where(Escalation.ticket_id == ticket.id).order_by(Escalation.id)
        )
    ).scalars().all()


async def test_a_handoff_pauses_the_ai_and_tells_both_sides(session, console):
    ticket = await _say(session, "hand-1", "I want to talk to a human please")
    assert ticket.status == "escalated"
    [escalation] = await _escalations(session, ticket)
    assert (escalation.reason_code, escalation.status) == ("customer_requested_human", "queued")
    assert escalation.handoff_packet["ticket_reference"] == ticket.reference
    assert escalation.handoff_packet["summary"]
    [note] = await _replies(session, "hand-1")
    assert ticket.reference in note.body

    # recorded like any other run
    run = (
        await session.execute(select(AgentRun).where(AgentRun.ticket_id == ticket.id))
    ).scalar_one()
    assert run.outcome == "escalated" and run.finished_at and run.latency_ms is not None
    step = (
        await session.execute(
            select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.node == "escalate")
        )
    ).scalar_one()
    assert step.output["reason_code"] == "customer_requested_human"

    # handing back needs a note for the AI to work from
    response = await console.post(f"/{escalation.id}/return-to-ai", json={"note": ""})
    assert response.status_code == 422


async def test_asking_for_a_person_again_after_a_handback_is_heard(session, console):
    """Found by reading the code: the second request looked like the first one
    being replayed, so it was dropped. No reply, and nobody was told."""
    ticket = await _say(session, "again-1", "I want to talk to a human please")
    [first] = await _escalations(session, ticket)
    response = await console.post(f"/{first.id}/return-to-ai", json={"note": "Ships Monday."})
    assert response.json() == {"resumed": True, "outcome": "answered"}

    await _say(session, "again-1", "No, I want to talk to a human please")

    assert ticket.status == "escalated"
    assert [e.status for e in await _escalations(session, ticket)] == ["returned_to_ai", "queued"]
    assert len(await _replies(session, "again-1")) == 3  # handoff, answer, handoff


async def test_handing_back_a_ticket_the_ai_crashed_on(session, console, monkeypatch):
    """A crash leaves no paused run to carry on, so the AI starts over."""
    async def crash(*args, **kwargs):
        raise RuntimeError("every provider is down")

    with monkeypatch.context() as m:
        m.setattr(tasks, "run_agent", crash)
        ticket = await _say(session, "crash-1", "What is your return policy?")
    [escalation] = await _escalations(session, ticket)
    assert escalation.reason_code == "system_error"

    response = await console.post(f"/{escalation.id}/return-to-ai", json={"note": "Try again."})

    assert response.json()["resumed"] is True
    assert ticket.status == "ai_working"
    assert len(await _replies(session, "crash-1")) == 2  # the apology, then a real answer


async def test_a_failed_handback_leaves_the_ticket_with_the_person(session, console, monkeypatch):
    ticket = await _say(session, "fail-1", "I want to talk to a human please")
    [escalation] = await _escalations(session, ticket)
    await console.post(f"/{escalation.id}/claim")

    async def crash(*args, **kwargs):
        raise RuntimeError("every provider is down")

    with monkeypatch.context() as m:
        m.setattr("app.agent.nodes.answer.record_step", crash)
        response = await console.post(f"/{escalation.id}/return-to-ai", json={"note": "Go on."})

    assert response.status_code == 502
    await session.refresh(ticket)
    await session.refresh(escalation)
    assert (ticket.status, escalation.status) == ("human_working", "claimed")

    # and it can be handed back again once the AI is well
    response = await console.post(f"/{escalation.id}/return-to-ai", json={"note": "Go on."})
    assert response.json()["resumed"] is True
    assert len(await _replies(session, "fail-1")) == 2


async def test_the_ai_reads_what_was_said_while_a_person_had_the_ticket(session, console):
    ticket = await _say(session, "read-1", "I want to talk to a human please")
    [escalation] = await _escalations(session, ticket)
    await console.post(f"/{escalation.id}/reply", json={"text": "Your lamp ships on Monday."})
    await _say(session, "read-1", "And the blue mug?")  # stored, the AI stays quiet
    await console.post(f"/{escalation.id}/return-to-ai", json={"note": "Mug ships too."})

    prompt = (
        await session.execute(
            select(AgentStep.prompt)
            .join(AgentRun, AgentRun.id == AgentStep.run_id)
            .where(AgentRun.ticket_id == ticket.id, AgentStep.node == "answer")
            .order_by(AgentStep.id.desc())
            .limit(1)
        )
    ).scalar_one()
    assert "support person: Your lamp ships on Monday." in str(prompt)
    assert "And the blue mug?" in str(prompt)
