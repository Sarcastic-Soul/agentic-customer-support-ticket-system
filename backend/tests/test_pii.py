"""Stage 12 PII check: a card-like or OTP-like string in a customer message
never appears in a recorded prompt. docs/decisions/0003-prototype-scope.md
calls this non-negotiable ("PII redaction with messages.body_redacted...
so what the model saw is on the record"). Regex rules for cards and OTPs,
Presidio for names, emails, phones and IDs - see app/core/pii.py.
"""

from sqlalchemy import select

from app.core.pii import redact_pii
from app.ingress.pipeline import ingest_message
from app.models import AgentStep, Ticket


def test_personal_details_are_masked():
    for text, secret, label in [
        ("charge my card 4111 1111 1111 1111 please", "4111", "CARD"),
        ("card number is 4111111111111111 thanks", "4111", "CARD"),
        ("my OTP is 583920, please use it", "583920", "CODE"),
        ("verification code: 4821 was just sent", "4821", "CODE"),
        ("reach me at priya.s@gmail.com", "priya.s", "EMAIL"),
        ("reach me on 9876543210", "9876543210", "PHONE"),
        ("Hi I am Priya Sharma and my parcel is late", "Priya", "NAME"),
        ("mera naam Rohan Sharma hai, order kab aayega", "Rohan", "NAME"),
        ("my PAN is ABCDE1234F", "ABCDE1234F", ""),
    ]:
        masked = redact_pii(text)
        assert secret not in masked, text
        assert f"[REDACTED_{label}" in masked, text


def test_what_the_agent_needs_is_left_alone():
    for text in [
        "where is my order ORD-10432, placed last week",
        "ORD-10432 and TXN-5521 - do you ship to Singapore?",
        "I was charged 4200 for this order, that seems wrong",
        "hi, when will my refund arrive",
        "bot se nahi, kisi insaan se baat karao please",  # Hindi words are not names
        "mera refund kab aayega, bahut din ho gaye",
        "",
        None,
    ]:
        assert redact_pii(text) == text
    address = redact_pii("please change it to 123 Elm Street, Suite 641, Austin")
    assert "Elm Street" in address and "Suite 641" in address


def test_cards_are_still_masked_when_presidio_breaks(monkeypatch):
    def boom():
        raise RuntimeError("model missing")

    monkeypatch.setattr("app.core.pii._analyzer", boom)
    monkeypatch.setattr("app.core.pii._presidio_failed", False)
    masked = redact_pii("card 4111111111111111, I am Priya Sharma")
    assert "[REDACTED_CARD]" in masked and "Priya Sharma" in masked


async def test_card_number_never_reaches_a_recorded_prompt(session, monkeypatch):
    """End to end: a customer message containing a card number, run through
    the real graph (stub LLM, so no network call, but the real
    prepare/answer/verify prompt-building code paths), must never surface
    that card number in any agent_steps.prompt row.
    """
    monkeypatch.setattr("app.llm.registry.settings.llm_provider", "stub")

    from app.agent.run import run_agent

    message = await ingest_message(
        session,
        channel="web",
        external_thread_id="pii-test-session-2",
        sender_external_id="pii-test-session-2",
        text="hi, my card number is 4111 1111 1111 1111, can you check my order status",
        external_message_id="pii-test-2",
        raw_payload={},
    )
    await session.flush()
    # The original is kept for the record; only the masked copy is used in prompts
    assert "4111" in message.body and "4111" not in message.body_redacted

    ticket = (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id == message.conversation_id)
        )
    ).scalar_one()
    await run_agent(
        session,
        ticket_id=ticket.id,
        conversation_id=message.conversation_id,
        customer_id=message.conversation.customer_id,
        channel="web",
        external_thread_id=message.conversation.external_thread_id,
        message_id=message.id,
        latest_message=message.body_redacted or message.body,
        owns_session=False,
    )
    await session.flush()

    steps = (
        await session.execute(
            select(AgentStep).where(AgentStep.prompt.is_not(None))
        )
    ).scalars().all()
    assert steps, "expected at least one recorded prompt"
    for step in steps:
        assert "4111 1111 1111 1111" not in step.prompt
        assert "4111111111111111" not in step.prompt

    # and the second, follow-up turn's history (built from the first
    # message) must also come through redacted, not just the first turn's
    # own latest_message
    follow_up = await ingest_message(
        session,
        channel="web",
        external_thread_id="pii-test-session-2",
        sender_external_id="pii-test-session-2",
        text="did you get that",
        external_message_id="pii-test-2b",
        raw_payload={},
    )
    await session.flush()
    await run_agent(
        session,
        ticket_id=ticket.id,
        conversation_id=follow_up.conversation_id,
        customer_id=follow_up.conversation.customer_id,
        channel="web",
        external_thread_id=follow_up.conversation.external_thread_id,
        message_id=follow_up.id,
        latest_message=follow_up.body_redacted or follow_up.body,
        owns_session=False,
    )
    await session.flush()

    steps = (
        await session.execute(
            select(AgentStep).where(AgentStep.prompt.is_not(None))
        )
    ).scalars().all()
    for step in steps:
        assert "4111 1111 1111 1111" not in step.prompt
