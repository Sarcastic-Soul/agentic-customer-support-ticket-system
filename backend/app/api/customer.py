"""Customer-facing chat API: email login, ticket history, current conversation.

Login resolves/creates the same (channel="web", external_id=email) identity the
chat WebSocket uses, so the login and the chat share one customer and one
thread. Who the customer is comes from the signed session cookie on every
other route - see app/core/customer_auth.py for what that does and doesn't
prove.
"""

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.customer_auth import (
    COOKIE_NAME,
    CustomerSession,
    get_current_customer,
    set_session_cookie,
)
from app.core.identity import resolve_customer
from app.db.session import get_session
from app.models import Conversation, Message, Ticket

router = APIRouter(prefix="/api/customer", tags=["customer"])


class LoginRequest(BaseModel):
    email: str

    @field_validator("email")
    @classmethod
    def normalize(cls, value: str) -> str:
        value = value.strip().lower()
        if "@" not in value or len(value) < 3:
            raise ValueError("not a valid email")
        return value


class LoginResponse(BaseModel):
    email: str
    created: bool


@router.post("/login", response_model=LoginResponse)
async def login(
    body: LoginRequest, response: Response, session: AsyncSession = Depends(get_session)
) -> LoginResponse:
    if not settings.is_dev:
        raise HTTPException(403, "email login without a verification code is only for local use")
    customer, created = await resolve_customer(session, channel="web", external_id=body.email)
    current = CustomerSession(customer_id=customer.id, email=body.email)
    await session.commit()
    set_session_cookie(response, current)
    return LoginResponse(email=body.email, created=created)


@router.post("/logout", status_code=204)
async def logout(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME)


class CustomerTicketSummary(BaseModel):
    id: int
    reference: str
    channel: str
    intent: str | None
    status: str
    created_at: datetime
    resolved_at: datetime | None


@router.get("/tickets", response_model=list[CustomerTicketSummary])
async def list_my_tickets(
    customer: CustomerSession = Depends(get_current_customer),
    session: AsyncSession = Depends(get_session),
) -> list[CustomerTicketSummary]:
    """The signed-in customer's own tickets."""
    rows = (
        await session.execute(
            select(Ticket)
            .where(Ticket.customer_id == customer.customer_id)
            .order_by(Ticket.created_at.desc())
        )
    ).scalars().all()
    return [
        CustomerTicketSummary(
            id=t.id, reference=t.reference, channel=t.channel, intent=t.intent,
            status=t.status, created_at=t.created_at, resolved_at=t.resolved_at,
        )
        for t in rows
    ]


class CustomerMessage(BaseModel):
    id: int
    role: str
    text: str
    created_at: datetime


@router.get("/messages", response_model=list[CustomerMessage])
async def get_current_messages(
    customer: CustomerSession = Depends(get_current_customer),
    session: AsyncSession = Depends(get_session),
) -> list[CustomerMessage]:
    """History of this customer's current (not-closed) web conversation, so
    the chat widget can restore it after a page refresh or reconnect instead
    of starting blank - the WS itself only forwards new replies going
    forward (app/ingress/web.py), it never replays history.
    """
    conversation = (
        await session.execute(
            select(Conversation)
            .where(
                Conversation.customer_id == customer.customer_id,
                Conversation.channel == "web",
                Conversation.status != "closed",
            )
            .order_by(Conversation.last_message_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if conversation is None:
        return []

    rows = (
        await session.execute(
            select(Message)
            .where(Message.conversation_id == conversation.id)
            .order_by(Message.created_at)
        )
    ).scalars().all()
    return [
        CustomerMessage(id=m.id, role=m.role, text=m.body, created_at=m.created_at)
        for m in rows
        if m.role in ("customer", "assistant", "human_agent")
    ]
