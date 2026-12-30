"""Outgoing customer messages: save first, send second.

Code that wants to tell the customer something calls queue_message(), which
only writes a row with delivery_status "pending". Whoever owns the transaction
commits, then calls deliver_pending(). Sending before the commit could tell a
customer "your order is cancelled" and then lose the cancellation to a crash.

If the process dies between the commit and the send, the row is still
"pending" and the worker's sweep (deliver_stale) picks it up. That makes
delivery at-least-once: a crash right after the provider accepted a message
can send it twice, which beats never sending it. "pending" is ours alone -
Twilio's status callbacks write their own "queued" into the same column.
"""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.base import Channel, OutboundMessage
from app.channels.registry import get_adapter
from app.db.session import async_session_factory
from app.logging import get_logger
from app.models import Conversation, Message

logger = get_logger(__name__)

PENDING = "pending"
STALE_AFTER = timedelta(seconds=60)
# Past this, a late reply is more confusing than useful - leave it for a person
GIVE_UP_AFTER = timedelta(hours=1)


async def queue_message(
    session: AsyncSession, *, conversation_id: int, channel: str, role: str, text: str
) -> Message:
    message = Message(
        conversation_id=conversation_id, role=role, body=text, channel=channel,
        direction="outbound", delivery_status=PENDING,
    )
    session.add(message)
    await session.flush()
    return message


async def deliver_pending(
    session: AsyncSession, conversation_id: int, *, owns_session: bool = True
) -> None:
    """Sends this conversation's pending messages, oldest first. Call it after
    the commit. Each row is locked while it is being sent, so the sweep and
    the normal path never send the same one. Never raises for a failed send.
    """
    finish = session.commit if owns_session else session.flush
    last_id = 0
    while True:
        message = (
            await session.execute(
                select(Message)
                .where(
                    Message.conversation_id == conversation_id,
                    Message.delivery_status == PENDING,
                    Message.id > last_id,
                )
                .order_by(Message.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
        ).scalar_one_or_none()
        if message is None:
            await finish()
            return
        last_id = message.id

        conversation = await session.get(Conversation, conversation_id)
        try:
            adapter = get_adapter(Channel(message.channel))
            receipt = await adapter.send(
                OutboundMessage(
                    channel=adapter.channel,
                    external_thread_id=conversation.external_thread_id,
                    conversation_id=conversation_id,
                    text=message.body,
                    role=message.role,
                )
            )
        except Exception:  # noqa: BLE001 - stays pending, the sweep retries it
            logger.warning("outbound_send_error", message_id=last_id, exc_info=True)
        else:
            message.delivery_status = "sent" if receipt.ok else "failed"
            if receipt.ok and receipt.detail:
                message.external_message_id = receipt.detail
        await finish()


async def deliver_stale() -> int:
    """Retries messages that were saved but never sent. Returns how many
    conversations had any."""
    now = datetime.now(UTC)
    async with async_session_factory() as session:
        conversation_ids = (
            await session.execute(
                select(Message.conversation_id)
                .where(
                    Message.delivery_status == PENDING,
                    Message.created_at < now - STALE_AFTER,
                    Message.created_at > now - GIVE_UP_AFTER,
                )
                .distinct()
            )
        ).scalars().all()
        for conversation_id in conversation_ids:
            await deliver_pending(session, conversation_id)
    if conversation_ids:
        logger.info("outbound_sweep", conversations=len(conversation_ids))
    return len(conversation_ids)


async def deliver_stale_job(ctx: dict) -> int:
    """arq cron entrypoint."""
    return await deliver_stale()
