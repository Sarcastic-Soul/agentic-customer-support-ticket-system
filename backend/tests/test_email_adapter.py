"""EmailAdapter.send() needs a DB lookup for both the recipient address and
threading headers (see its docstring - a real bug was found live where the
thread-root Message-ID was used as the To: address instead of a real email
lookup). Tested against the real session fixture for the lookup logic; the
SMTP call itself is mocked, no real mailbox needed.
"""

from unittest.mock import patch

import pytest

from app.channels.base import OutboundMessage
from app.channels.email import EmailAdapter
from app.models import Conversation, Customer, CustomerIdentity, Message, Ticket


@pytest.fixture(autouse=True)
def _email_account(monkeypatch):
    """Sending needs an account; _send_sync is patched, so nothing goes out."""
    monkeypatch.setattr("app.channels.email.settings.support_email", "help@example.com")
    monkeypatch.setattr("app.channels.email.settings.support_email_app_password", "x")


async def _make_thread(session, *, thread_id: str, subject: str | None) -> Conversation:
    identity_email = f"{thread_id.replace('@', '-at-')}@example.com"
    customer = Customer(full_name="Test Customer")  # deliberately no Customer.email set -
    session.add(customer)  # the recipient must come from CustomerIdentity, not this column
    await session.flush()

    session.add(
        CustomerIdentity(customer_id=customer.id, channel="email", external_id=identity_email)
    )

    conversation = Conversation(
        customer_id=customer.id, channel="email", external_thread_id=thread_id
    )
    session.add(conversation)
    await session.flush()

    ticket = Ticket(
        reference=f"T-EMAIL-{customer.id}", customer_id=customer.id,
        conversation_id=conversation.id, channel="email", subject=subject,
    )
    session.add(ticket)

    session.add(
        Message(
            conversation_id=conversation.id, role="customer", body="help please",
            channel="email", direction="inbound", external_message_id=f"{thread_id}-msg1",
        )
    )
    await session.flush()
    return conversation


async def test_a_reply_goes_to_the_customer_in_the_same_thread(session):
    """external_thread_id is a Message-ID. It was once used as the To: address."""
    with patch("app.channels.email.async_session_factory") as factory:
        factory.return_value.__aenter__.return_value = session
        adapter = EmailAdapter()
        for thread, subject, sent_subject in [
            ("one@mail.example.com", "Order missing", "Re: Order missing"),
            ("two@mail.example.com", "Re: Order missing", "Re: Order missing"),
        ]:
            await _make_thread(session, thread_id=thread, subject=subject)
            with patch.object(adapter, "_send_sync") as smtp:
                await adapter.send(
                    OutboundMessage(channel="email", external_thread_id=thread, text="On its way.")
                )
            mail = smtp.call_args.args[0]
            assert mail["To"] == f"{thread.replace('@', '-at-')}@example.com"
            assert mail["Subject"] == sent_subject
            assert mail["In-Reply-To"] == f"<{thread}-msg1>"

        with patch.object(adapter, "_send_sync") as smtp:
            receipt = await adapter.send(
                OutboundMessage(channel="email", external_thread_id="never-seen", text="hi")
            )
        assert not receipt.ok and not smtp.called


async def test_sending_reports_what_happened(monkeypatch):
    reply = OutboundMessage(channel="email", external_thread_id="x", text="hi")
    adapter = EmailAdapter()

    def delivered(mail):
        mail["Message-ID"] = "<generated-id@example.com>"

    with patch.object(adapter, "_reply_context", return_value=("a@example.com", None, "Subject")):
        with patch.object(adapter, "_send_sync", side_effect=delivered):
            receipt = await adapter.send(reply)
            assert receipt.ok and receipt.detail == "generated-id@example.com"
        with patch.object(adapter, "_send_sync", side_effect=RuntimeError("SMTP down")):
            assert not (await adapter.send(reply)).ok

    monkeypatch.setattr("app.channels.email.settings.support_email", "")
    with patch.object(adapter, "_send_sync") as smtp:
        receipt = await adapter.send(reply)
    assert not smtp.called and not receipt.ok and "not set up" in receipt.detail
