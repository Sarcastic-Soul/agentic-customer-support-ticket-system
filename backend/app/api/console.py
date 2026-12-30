"""The human agent console API. Stage 6 delivered the escalation mechanics
without auth (noted loudly there, not quietly); Stage 9 adds it - every
route below requires a valid human_agents JWT (see app/core/auth.py).
"""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.run import resume_agent
from app.core.auth import get_current_agent
from app.core.locks import conversation_lock
from app.core.outbound import deliver_pending, queue_message
from app.core.tickets import transition_ticket
from app.db.session import get_session
from app.logging import get_logger
from app.models import (
    Customer,
    Escalation,
    HumanAgent,
    Message,
    Order,
    Refund,
    Ticket,
    TicketEvent,
    Transaction,
)

logger = get_logger(__name__)

router = APIRouter(
    prefix="/api/console", tags=["console"], dependencies=[Depends(get_current_agent)]
)


class EscalationSummary(BaseModel):
    id: int
    ticket_id: int
    ticket_reference: str
    reason_code: str
    priority: str
    status: str
    required_skill: str | None
    created_at: datetime


class EscalationDetail(EscalationSummary):
    handoff_packet: dict
    claimed_by: int | None
    human_note: str | None


class TranscriptMessage(BaseModel):
    id: int
    role: str
    body: str
    direction: str
    created_at: datetime


class ClaimResponse(BaseModel):
    claimed: bool
    escalation: EscalationDetail | None = None


class ReplyRequest(BaseModel):
    text: str
    agent_name: str = "agent"  # stand-in for auth (Stage 9); who sent this reply


class ReturnToAIRequest(BaseModel):
    note: str = Field(min_length=1)


class ResolveRequest(BaseModel):
    summary: str


PRIORITY_ORDER = {"P1": 0, "P2": 1, "P3": 2, "P4": 3}


async def _load_ticket(session: AsyncSession, ticket_id: int) -> Ticket:
    ticket = await session.get(Ticket, ticket_id)
    if ticket is None:
        raise HTTPException(404, "ticket not found")
    return ticket


@router.get("/queue", response_model=list[EscalationSummary])
async def get_queue(
    skill: str | None = None,
    mine: bool = False,
    agent: HumanAgent = Depends(get_current_agent),
    session: AsyncSession = Depends(get_session),
) -> list[EscalationSummary]:
    """Unclaimed queue by default. `mine=true` instead lists escalations this
    agent has claimed and not yet resolved/returned - otherwise a claimed
    ticket has no list it appears on at all.
    """
    query = select(Escalation, Ticket.reference).join(Ticket, Ticket.id == Escalation.ticket_id)
    if mine:
        query = query.where(Escalation.claimed_by == agent.id, Escalation.status == "claimed")
    else:
        query = query.where(Escalation.status == "queued")
        if skill:
            query = query.where(Escalation.required_skill == skill)
    rows = (await session.execute(query)).all()

    rows.sort(key=lambda r: (PRIORITY_ORDER.get(r[0].priority, 9), r[0].created_at))
    return [
        EscalationSummary(
            id=e.id, ticket_id=e.ticket_id, ticket_reference=ref,
            reason_code=e.reason_code, priority=e.priority, status=e.status,
            required_skill=e.required_skill, created_at=e.created_at,
        )
        for e, ref in rows
    ]


@router.get("/escalations/{escalation_id}", response_model=EscalationDetail)
async def get_escalation(
    escalation_id: int, session: AsyncSession = Depends(get_session)
) -> EscalationDetail:
    escalation = await session.get(Escalation, escalation_id)
    if escalation is None:
        raise HTTPException(404, "escalation not found")
    ticket = await _load_ticket(session, escalation.ticket_id)
    return EscalationDetail(
        id=escalation.id, ticket_id=escalation.ticket_id, ticket_reference=ticket.reference,
        reason_code=escalation.reason_code, priority=escalation.priority, status=escalation.status,
        required_skill=escalation.required_skill, created_at=escalation.created_at,
        handoff_packet=escalation.handoff_packet, claimed_by=escalation.claimed_by,
        human_note=escalation.human_note,
    )


@router.get("/escalations/{escalation_id}/transcript", response_model=list[TranscriptMessage])
async def get_transcript(
    escalation_id: int, session: AsyncSession = Depends(get_session)
) -> list[TranscriptMessage]:
    escalation = await session.get(Escalation, escalation_id)
    if escalation is None:
        raise HTTPException(404, "escalation not found")
    ticket = await _load_ticket(session, escalation.ticket_id)

    messages = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == ticket.conversation_id)
            .order_by(Message.created_at)
        )
    ).scalars().all()
    return [
        TranscriptMessage(
            id=m.id, role=m.role, body=m.body, direction=m.direction, created_at=m.created_at
        )
        for m in messages
    ]


@router.post("/escalations/{escalation_id}/claim", response_model=ClaimResponse)
async def claim_escalation(
    escalation_id: int,
    agent: HumanAgent = Depends(get_current_agent),
    session: AsyncSession = Depends(get_session),
) -> ClaimResponse:
    """Atomic claim: FOR UPDATE SKIP LOCKED so two agents can never grab the
    same ticket, then a plain status check to reject an already-claimed one.
    """
    locked = (
        await session.execute(
            select(Escalation)
            .where(Escalation.id == escalation_id, Escalation.status == "queued")
            .with_for_update(skip_locked=True)
        )
    ).scalar_one_or_none()
    if locked is None:
        return ClaimResponse(claimed=False)

    locked.status = "claimed"
    locked.claimed_at = datetime.now(UTC)
    locked.claimed_by = agent.id

    ticket = await _load_ticket(session, locked.ticket_id)
    await transition_ticket(session, ticket, "human_working", actor_type="human")
    await session.commit()

    return ClaimResponse(
        claimed=True,
        escalation=EscalationDetail(
            id=locked.id, ticket_id=locked.ticket_id, ticket_reference=ticket.reference,
            reason_code=locked.reason_code, priority=locked.priority, status=locked.status,
            required_skill=locked.required_skill, created_at=locked.created_at,
            handoff_packet=locked.handoff_packet, claimed_by=locked.claimed_by,
            human_note=locked.human_note,
        ),
    )


@router.post("/escalations/{escalation_id}/reply")
async def send_reply(
    escalation_id: int, body: ReplyRequest, session: AsyncSession = Depends(get_session)
) -> dict:
    """Human reply, sent through the same channel adapter the customer used
    - the customer sees one continuous thread, not "AI" then "human" as
    different actors on different channels.
    """
    escalation = await session.get(Escalation, escalation_id)
    if escalation is None:
        raise HTTPException(404, "escalation not found")
    ticket = await _load_ticket(session, escalation.ticket_id)
    conversation_id = ticket.conversation_id
    reply = await queue_message(
        session, conversation_id=conversation_id, channel=ticket.channel,
        role="human_agent", text=body.text,
    )
    if ticket.first_response_at is None:
        ticket.first_response_at = datetime.now(UTC)
    await session.commit()
    await deliver_pending(session, conversation_id)
    return {"sent": True, "delivered": reply.delivery_status == "sent"}


@router.post("/escalations/{escalation_id}/return-to-ai")
async def return_to_ai(
    escalation_id: int, body: ReturnToAIRequest, session: AsyncSession = Depends(get_session)
) -> dict:
    """Resumes the paused graph with the human's note - the AI continues
    from its checkpoint, not from scratch (see app/agent/run.resume_agent).
    If the AI fails, the ticket goes back to the person: it must never sit
    with an AI that isn't going to answer.
    """
    escalation = await session.get(Escalation, escalation_id)
    if escalation is None:
        raise HTTPException(404, "escalation not found")
    ticket = await _load_ticket(session, escalation.ticket_id)

    # Same lock as the worker: a message the customer sends while the AI is
    # picking the ticket back up waits, instead of being skipped as
    # "a person has this".
    async with conversation_lock(ticket.conversation_id):
        await session.refresh(escalation, with_for_update=True)
        if escalation.status not in ("claimed", "queued"):
            raise HTTPException(409, f"escalation is already {escalation.status}")
        ticket_id, was_claimed = ticket.id, escalation.status == "claimed"

        escalation.status = "returned_to_ai"
        escalation.human_note = body.note
        await transition_ticket(session, ticket, "ai_working", actor_type="human")
        await session.flush()

        try:
            final_state = await resume_agent(
                session, ticket_id=ticket_id,
                resume_payload={"action": "return_to_ai", "note": body.note},
                publish_progress=True,
            )
        except Exception as exc:  # noqa: BLE001 - whatever broke, a person keeps the ticket
            logger.exception("return_to_ai_failed", ticket_id=ticket_id)
            await _keep_with_person(session, escalation_id, was_claimed=was_claimed)
            raise HTTPException(
                502, "The AI couldn't take this back, so it is still with you."
            ) from exc
    return {"resumed": True, "outcome": final_state.get("outcome")}


async def _keep_with_person(
    session: AsyncSession, escalation_id: int, *, was_claimed: bool
) -> None:
    await session.rollback()
    escalation = await session.get(Escalation, escalation_id, populate_existing=True)
    ticket = await session.get(Ticket, escalation.ticket_id, populate_existing=True)
    escalation.status = "claimed" if was_claimed else "queued"
    if ticket.status == "ai_working":  # the failed run had already saved this
        await transition_ticket(
            session, ticket, "escalated", actor_type="system",
            payload={"reason": "the AI failed after the handback"},
        )
        if was_claimed:
            await transition_ticket(session, ticket, "human_working", actor_type="system")
    await session.commit()


@router.post("/escalations/{escalation_id}/resolve")
async def resolve_escalation(
    escalation_id: int, body: ResolveRequest, session: AsyncSession = Depends(get_session)
) -> dict:
    """Marks the escalation (and ticket) resolved. Does not resume the
    paused graph - there is nothing more for the AI to do, and an
    interrupted LangGraph thread left unresumed is inert, not a leak.
    """
    escalation = await session.get(Escalation, escalation_id)
    if escalation is None:
        raise HTTPException(404, "escalation not found")

    escalation.status = "resolved"
    escalation.resolved_at = datetime.now(UTC)

    ticket = await _load_ticket(session, escalation.ticket_id)
    await transition_ticket(
        session, ticket, "closed", actor_type="human", payload={"summary": body.summary}
    )
    ticket.resolution = "human_resolved"
    ticket.resolution_summary = body.summary
    ticket.resolved_at = datetime.now(UTC)

    await session.commit()
    return {"resolved": True}


@router.get("/stats")
async def queue_stats(session: AsyncSession = Depends(get_session)) -> dict:
    rows = (
        await session.execute(
            select(Escalation.priority, Escalation.reason_code).where(Escalation.status == "queued")
        )
    ).all()
    return {
        "queued": len(rows),
        "by_priority": {p: sum(1 for row in rows if row[0] == p) for p in PRIORITY_ORDER},
    }


# ---------- refund approval queue ----------
#
# Refunds the AI may not approve itself (over the ceiling, or no matching
# fault) land here as status "requested" instead of escalating the whole
# ticket. Approving or rejecting one is a single click for a human, and the
# AI keeps the conversation. See docs/decisions/0007-fewer-handoffs.md.


class ApprovalOut(BaseModel):
    refund_id: int
    ticket_id: int | None
    ticket_reference: str | None
    customer_name: str
    order_number: str | None
    txn_ref: str
    payment_amount: Decimal
    amount: Decimal
    reason: str
    requested_by_type: str
    created_at: datetime


class ApprovalDecision(BaseModel):
    note: str = ""  # sent to the customer on reject


async def _save_and_notify(session: AsyncSession, ticket: Ticket | None, text: str) -> None:
    """Saves the decision, then tells the customer about it - in that order."""
    if ticket is None or ticket.conversation_id is None:
        await session.commit()
        return
    conversation_id = ticket.conversation_id
    await queue_message(
        session, conversation_id=conversation_id, channel=ticket.channel,
        role="human_agent", text=text,
    )
    await session.commit()
    await deliver_pending(session, conversation_id)


@router.get("/approvals", response_model=list[ApprovalOut])
async def list_approvals(session: AsyncSession = Depends(get_session)) -> list[ApprovalOut]:
    rows = (
        await session.execute(
            select(Refund, Transaction, Customer, Order, Ticket)
            .join(Transaction, Refund.transaction_id == Transaction.id)
            .join(Customer, Transaction.customer_id == Customer.id)
            .outerjoin(Order, Transaction.order_id == Order.id)
            .outerjoin(Ticket, Refund.ticket_id == Ticket.id)
            .where(Refund.status == "requested")
            .order_by(Refund.created_at)
        )
    ).all()
    return [
        ApprovalOut(
            refund_id=refund.id, ticket_id=ticket.id if ticket else None,
            ticket_reference=ticket.reference if ticket else None,
            customer_name=customer.full_name,
            order_number=order.order_number if order else None,
            txn_ref=txn.txn_ref, payment_amount=txn.amount, amount=refund.amount,
            reason=refund.reason, requested_by_type=refund.requested_by_type,
            created_at=refund.created_at,
        )
        for refund, txn, customer, order, ticket in rows
    ]


async def _load_pending_refund(session: AsyncSession, refund_id: int) -> Refund:
    # Locked so two people clicking at once can't both decide it
    refund = await session.get(Refund, refund_id, with_for_update=True)
    if refund is None:
        raise HTTPException(404, "refund not found")
    if refund.status != "requested":
        raise HTTPException(409, f"refund is already {refund.status}")
    return refund


@router.post("/approvals/{refund_id}/approve")
async def approve_refund(
    refund_id: int,
    session: AsyncSession = Depends(get_session),
    agent: HumanAgent = Depends(get_current_agent),
) -> dict:
    refund = await _load_pending_refund(session, refund_id)
    refund.status = "approved"
    refund.approved_by = agent.id
    refund.expected_credit_by = date.today() + timedelta(days=7)

    ticket = await session.get(Ticket, refund.ticket_id) if refund.ticket_id else None
    if ticket is not None:
        session.add(TicketEvent(
            ticket_id=ticket.id, event_type="refund_approved", actor_type="human",
            actor_id=str(agent.id), payload={"refund_id": refund.id, "amount": str(refund.amount)},
        ))
    await _save_and_notify(
        session, ticket,
        f"Good news - your refund of ₹{refund.amount:,.2f} has been approved. Refunds to the "
        "original payment method take 5-7 business days to show up.",
    )
    return {"approved": True}


@router.post("/approvals/{refund_id}/reject")
async def reject_refund(
    refund_id: int,
    body: ApprovalDecision,
    session: AsyncSession = Depends(get_session),
    agent: HumanAgent = Depends(get_current_agent),
) -> dict:
    refund = await _load_pending_refund(session, refund_id)
    refund.status = "rejected"
    refund.approved_by = agent.id

    ticket = await session.get(Ticket, refund.ticket_id) if refund.ticket_id else None
    if ticket is not None:
        session.add(TicketEvent(
            ticket_id=ticket.id, event_type="refund_rejected", actor_type="human",
            actor_id=str(agent.id), payload={"refund_id": refund.id, "note": body.note},
        ))
    text = "We reviewed your refund request and couldn't approve it this time."
    if body.note.strip():
        text += f" {body.note.strip()}"
    await _save_and_notify(session, ticket, text)
    return {"rejected": True}
