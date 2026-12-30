"""EmailAdapter.send() needs a DB lookup for both the recipient address and
threading headers (see its docstring - a real bug was found live where the
thread-root Message-ID was used as the To: address instead of a real email
lookup). Tested against the real session fixture for the lookup logic; the
SMTP call itself is mocked, no real mailbox needed.
"""

from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from unittest.mock import patch

import pytest

from app.channels.base import OutboundMessage
from app.channels.email import EmailAdapter
from app.models import Conversation, Customer, CustomerIdentity, Message, Ticket
from app.workers import email_poll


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
            conversation = await _make_thread(session, thread_id=thread, subject=subject)
            with patch.object(adapter, "_send_sync") as smtp:
                await adapter.send(
                    OutboundMessage(
                        channel="email", external_thread_id=thread,
                        conversation_id=conversation.id, text="On its way.",
                    )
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


class _Mailbox:
    """A customer's mail app talking to the real poll job and the real send()."""

    def __init__(self, session, monkeypatch):
        self.session, self.monkeypatch, self.sent = session, monkeypatch, []
        self.adapter = EmailAdapter()
        monkeypatch.setattr(self.adapter, "_send_sync", self.sent.append)
        monkeypatch.setattr(email_poll.settings, "email_enabled", True)
        monkeypatch.setattr(session, "commit", session.flush)
        for module in ("app.channels.email", "app.workers.email_poll"):
            factory = patch(f"{module}.async_session_factory").start()
            factory.return_value.__aenter__.return_value = session

    async def write(
        self, message_id: str, *, subject: str, answering=None, sender="asha@mail.example.com"
    ) -> Message:
        mail = EmailMessage()
        mail["From"], mail["Subject"] = sender, subject
        mail["Message-ID"] = f"<{message_id}>"
        if answering is not None:  # RFC 5322: their References, then their Message-ID
            mail["In-Reply-To"] = answering["Message-ID"]
            mail["References"] = f"{answering['References']} {answering['Message-ID']}"
        mail.set_content("Where is my order?")
        self.monkeypatch.setattr(email_poll, "_fetch_unseen_sync", lambda: [mail.as_bytes()])
        stored = []

        async def enqueue(message_id):
            stored.append(await self.session.get(Message, message_id))

        self.monkeypatch.setattr(email_poll, "enqueue_handle_message", enqueue)
        assert await email_poll.poll_inbox() == 1
        return stored[0]

    async def answer(self, message: Message) -> EmailMessage:
        conversation = await self.session.get(Conversation, message.conversation_id)
        receipt = await self.adapter.send(
            OutboundMessage(
                channel="email", external_thread_id=conversation.external_thread_id,
                conversation_id=conversation.id, text="Soon.",
            )
        )
        assert receipt.ok, receipt.detail
        mail = self.sent[-1]
        mail["Message-ID"] = f"<reply-{len(self.sent)}@shop.example.com>"
        return mail


@pytest.fixture
def mailbox(session, monkeypatch):
    yield _Mailbox(session, monkeypatch)
    patch.stopall()


async def test_a_long_email_thread_stays_one_ticket(mailbox):
    first = await mailbox.write("m1@mail.example.com", subject="Order missing")
    reply = await mailbox.answer(first)
    assert reply["Subject"] == "Re: Order missing"

    for number in (2, 3, 4):
        message = await mailbox.write(
            f"m{number}@mail.example.com", subject=reply["Subject"], answering=reply
        )
        assert message.conversation_id == first.conversation_id, f"email {number}"
        reply = await mailbox.answer(message)
        assert reply["Subject"] == "Re: Order missing"
        assert reply["In-Reply-To"] == f"<m{number}@mail.example.com>"


async def test_writing_again_in_an_old_thread_still_gets_a_reply(mailbox, session):
    first = await mailbox.write("old1@mail.example.com", subject="Order missing")
    reply = await mailbox.answer(first)
    conversation = await session.get(Conversation, first.conversation_id)
    conversation.last_message_at = datetime.now(UTC) - timedelta(days=30)
    await session.flush()

    again = await mailbox.write("old2@mail.example.com", subject="Re: Late now", answering=reply)
    assert again.conversation_id != first.conversation_id
    reply = await mailbox.answer(again)
    assert reply["To"] == "asha@mail.example.com"
    assert reply["In-Reply-To"] == "<old2@mail.example.com>"
    assert reply["Subject"] == "Re: Late now"


async def test_someone_else_in_the_thread_is_not_treated_as_the_first_customer(mailbox, session):
    """A cc or a forward is enough to reply into another customer's thread."""
    first = await mailbox.write("cc1@mail.example.com", subject="Order missing")
    reply = await mailbox.answer(first)
    other = await mailbox.write(
        "cc2@mail.example.com", subject="Re: Order missing", answering=reply,
        sender="ben@mail.example.com",
    )
    owners = [
        (await session.get(Conversation, m.conversation_id)).customer_id for m in (first, other)
    ]
    assert owners[0] != owners[1]
    # and each answer goes to the person who asked, whoever wrote last
    assert (await mailbox.answer(first))["To"] == "asha@mail.example.com"
    assert (await mailbox.answer(other))["To"] == "ben@mail.example.com"
