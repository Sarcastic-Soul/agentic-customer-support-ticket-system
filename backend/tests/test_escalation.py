"""The interrupt()/Command(resume=...) path is Stage 6's core mechanic -
these tests exercise it against the real graph and a real (checkpointed)
Postgres-backed thread, not a mock. Runs on LLM_PROVIDER=stub (see
tests/test_worker.py for why that's the happy-path default, not a trap).
"""

import httpx
import pytest_asyncio
from sqlalchemy import select

from app.agent.run import resume_agent, run_agent
from app.core.auth import get_current_agent
from app.db.session import get_session
from app.ingress.pipeline import ingest_message
from app.main import app
from app.models import AgentRun, AgentStep, Escalation, HumanAgent, Message, Ticket
from app.workers import tasks
from app.workers.tasks import handle_message


async def _make_ticket(session, text: str, *, external_message_id: str):
    message = await ingest_message(
        session,
        channel="web",
        external_thread_id=external_message_id,  # unique per test, doubles as thread id seed
        sender_external_id=external_message_id,
        text=text,
        external_message_id=external_message_id,
        raw_payload={},
    )
    await session.flush()
    ticket = (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id == message.conversation_id)
        )
    ).scalar_one()
    return message, ticket


async def test_hard_trigger_escalates_and_pauses(session, monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")

    message, ticket = await _make_ticket(
        session, "I want to talk to a human please", external_message_id="esc-hard-1"
    )

    final_state = await run_agent(
        session,
        ticket_id=ticket.id,
        conversation_id=message.conversation_id,
        customer_id=message.conversation.customer_id,
        channel="web",
        external_thread_id=message.conversation.external_thread_id,
        message_id=message.id,
        latest_message=message.body,
        owns_session=False,
    )

    assert final_state["outcome"] == "escalated"
    assert "__interrupt__" in final_state  # paused, waiting for a person

    await session.refresh(ticket)
    assert ticket.status == "escalated"

    escalation = (
        await session.execute(select(Escalation).where(Escalation.ticket_id == ticket.id))
    ).scalar_one()
    assert escalation.reason_code == "customer_requested_human"
    assert escalation.status == "queued"
    assert escalation.handoff_packet["ticket_reference"] == ticket.reference
    assert escalation.handoff_packet["summary"]

    ack = (
        await session.execute(
            select(Message).where(
                Message.conversation_id == message.conversation_id, Message.direction == "outbound"
            )
        )
    ).scalar_one()
    assert ticket.reference in ack.body


async def test_return_to_ai_resumes_and_completes(session, monkeypatch):
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")

    message, ticket = await _make_ticket(
        session, "I want to talk to a human please", external_message_id="esc-resume-1"
    )

    await run_agent(
        session,
        ticket_id=ticket.id,
        conversation_id=message.conversation_id,
        customer_id=message.conversation.customer_id,
        channel="web",
        external_thread_id=message.conversation.external_thread_id,
        message_id=message.id,
        latest_message=message.body,
        owns_session=False,
    )
    await session.flush()

    escalation = (
        await session.execute(select(Escalation).where(Escalation.ticket_id == ticket.id))
    ).scalar_one()

    # mirrors what the console's /return-to-ai endpoint does before resuming
    ticket.status = "ai_working"
    escalation.status = "returned_to_ai"
    escalation.human_note = "Verified manually, go ahead and reassure the customer."
    await session.flush()

    final_state = await resume_agent(
        session,
        ticket_id=ticket.id,
        resume_payload={"action": "return_to_ai", "note": escalation.human_note},
        owns_session=False,
    )

    assert "__interrupt__" not in final_state
    assert final_state["outcome"] == "answered"
    assert final_state["draft"]

    await session.refresh(ticket)
    assert ticket.status == "ai_working"  # respond_node ran again, ticket already ai_working

    replies = (
        await session.execute(
            select(Message).where(
                Message.conversation_id == message.conversation_id, Message.direction == "outbound"
            )
        )
    ).scalars().all()
    assert len(replies) == 2  # the escalation ack, then the post-resume reply


# ---------- the whole way through the console ----------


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


async def test_a_handed_over_run_is_recorded_like_any_other(session, console):
    ticket = await _say(session, "record-1", "I want to talk to a human please")
    run = (
        await session.execute(select(AgentRun).where(AgentRun.ticket_id == ticket.id))
    ).scalar_one()
    assert run.outcome == "escalated"
    assert run.finished_at is not None
    assert run.latency_ms is not None
    step = (
        await session.execute(
            select(AgentStep).where(AgentStep.run_id == run.id, AgentStep.node == "escalate")
        )
    ).scalar_one()
    assert step.output["reason_code"] == "customer_requested_human"


async def test_an_empty_note_is_refused(session, console):
    ticket = await _say(session, "note-1", "I want to talk to a human please")
    [escalation] = await _escalations(session, ticket)
    response = await console.post(f"/{escalation.id}/return-to-ai", json={"note": ""})
    assert response.status_code == 422
