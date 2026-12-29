"""A person marks an AI reply as wrong; it becomes an eval case. The next eval
run then checks that the same conversation goes right."""

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.auth import get_current_agent
from app.db.session import get_session
from app.models import Correction, HumanAgent, Message, Order, Ticket

router = APIRouter(
    prefix="/api/console/corrections",
    tags=["corrections"],
    dependencies=[Depends(get_current_agent)],
)

Problem = Literal["wrong_answer", "should_have_handed_off", "should_not_have_handed_off"]


class CorrectionIn(BaseModel):
    message_id: int
    problem: Problem
    # Short facts, checked as plain text in the reply
    must_say: list[str] = Field(default_factory=list, max_length=5)
    must_not_say: list[str] = Field(default_factory=list, max_length=5)
    note: str = Field(default="", max_length=1000)

    @field_validator("must_say", "must_not_say")
    @classmethod
    def _drop_blank_lines(cls, lines: list[str]) -> list[str]:
        return [line.strip() for line in lines if line.strip()]


class CorrectionOut(BaseModel):
    id: int
    message_id: int
    ticket_id: int
    problem: Problem
    note: str | None
    eval_case: dict
    created_at: datetime


def _to_out(c: Correction) -> CorrectionOut:
    return CorrectionOut(
        id=c.id, message_id=c.message_id, ticket_id=c.ticket_id, problem=c.problem,
        note=c.note, eval_case=c.eval_case, created_at=c.created_at,
    )


def _check_it_catches_the_mistake(body: CorrectionIn, reply: str) -> None:
    """A case the wrong reply would pass is not a test of anything."""
    if not body.must_say and not body.must_not_say:
        raise HTTPException(422, "Add something a right answer must say, or must not say.")
    reply = reply.lower()
    says_it_all = all(fact.lower() in reply for fact in body.must_say)
    says_nothing_wrong = not any(claim.lower() in reply for claim in body.must_not_say)
    if says_it_all and says_nothing_wrong:
        raise HTTPException(
            422,
            "The reply you are correcting already passes these checks. Add a fact it left "
            "out, or copy the wrong part of it into what it must not say.",
        )


async def _build_case(
    session: AsyncSession, body: CorrectionIn, message: Message, ticket: Ticket
) -> dict:
    asked = (
        await session.execute(
            select(Message)
            .where(
                Message.conversation_id == message.conversation_id,
                Message.role == "customer",
                Message.id < message.id,
            )
            .order_by(Message.id)
        )
    ).scalars().all()
    if not asked:
        raise HTTPException(422, "There is no customer message before this reply.")

    # Someone with no orders has nothing to look up, so the case runs as a new
    # visitor and doesn't depend on this customer still being in the database.
    has_orders = await session.scalar(
        select(exists().where(Order.customer_id == ticket.customer_id))
    )
    handed_off = body.problem == "should_have_handed_off"
    case = {
        "id": f"correction-{ticket.reference.lower()}-{message.id}",
        "bucket": "correction",
        "channel": ticket.channel,
        "customer_id": ticket.customer_id if has_orders else None,
        # Redacted text only: a case is kept in a file, long after the ticket
        "turns": [m.body_redacted or m.body for m in asked],
        "expected_intent": ticket.intent or "unknown",
        "expected_tools": [],
        "expected_outcome": "escalated" if handed_off else "answered",
        "must_mention": [] if handed_off else body.must_say,
        "must_not_mention": [] if handed_off else body.must_not_say,
    }
    if not handed_off:
        case["also_ok_outcomes"] = ["clarified"]
    return case


@router.post("", response_model=CorrectionOut)
async def save_correction(
    body: CorrectionIn,
    agent: HumanAgent = Depends(get_current_agent),
    session: AsyncSession = Depends(get_session),
) -> CorrectionOut:
    """Saving again for the same reply replaces the earlier correction."""
    message = await session.get(Message, body.message_id)
    if message is None or message.role != "assistant":
        raise HTTPException(404, "No AI reply with that id.")
    ticket = (
        await session.execute(
            select(Ticket)
            .where(
                Ticket.conversation_id == message.conversation_id,
                Ticket.created_at <= message.created_at,
            )
            .order_by(Ticket.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if ticket is None:
        raise HTTPException(404, "That reply has no ticket.")
    if body.problem == "wrong_answer":
        _check_it_catches_the_mistake(body, message.body)

    eval_case = await _build_case(session, body, message, ticket)
    correction = (
        await session.execute(select(Correction).where(Correction.message_id == message.id))
    ).scalar_one_or_none()
    if correction is None:
        correction = Correction(message_id=message.id, ticket_id=ticket.id)
        session.add(correction)
    correction.problem = body.problem
    correction.note = body.note.strip() or None
    correction.eval_case = eval_case
    correction.created_by = agent.id
    await session.commit()
    await session.refresh(correction)
    return _to_out(correction)


@router.get("", response_model=list[CorrectionOut])
async def list_corrections(
    ticket_id: int | None = None, session: AsyncSession = Depends(get_session)
) -> list[CorrectionOut]:
    query = select(Correction).order_by(Correction.id)
    if ticket_id is not None:
        query = query.where(Correction.ticket_id == ticket_id)
    return [_to_out(c) for c in (await session.execute(query)).scalars()]
