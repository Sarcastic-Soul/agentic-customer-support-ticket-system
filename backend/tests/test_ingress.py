from sqlalchemy import select

from app.ingress.pipeline import ingest_message
from app.models import Customer, Ticket


async def _receive(session, message_id: str, text: str = "hello"):
    message = await ingest_message(
        session, channel="whatsapp", external_thread_id="+910000000042",
        sender_external_id="+910000000042", text=text, external_message_id=message_id,
        raw_payload={"text": text},
    )
    await session.flush()
    return message


async def test_a_new_message_opens_a_ticket_and_the_next_one_joins_it(session):
    first = await _receive(session, "wamid-1", "where is my order ORD-10432?")
    assert first.body == "where is my order ORD-10432?"
    customer = await session.get(Customer, first.conversation.customer_id)
    assert customer.verified is False
    ticket = (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id == first.conversation_id)
        )
    ).scalar_one()
    assert ticket.status == "new" and ticket.reference.startswith("T-")

    second = await _receive(session, "wamid-2")
    assert second.conversation_id == first.conversation_id
    assert second.conversation.customer_id == customer.id


async def test_a_message_delivered_twice_is_dropped(session):
    """Twilio retries webhooks and mailboxes re-deliver."""
    assert await _receive(session, "wamid-1") is not None
    assert await _receive(session, "wamid-1") is None
