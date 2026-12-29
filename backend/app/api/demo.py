"""Backs the /demo page: sample customers to chat as, and the trace of what the
AI did for them. Mounted only when ENV=dev, like the simulators in dev.py.

The list holds no order numbers of its own. Each situation is looked up by what
is true in the data (paid twice, return period over), so a used-up order is
skipped and a situation that no longer exists is left out.
"""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.admin import AgentRunOut, get_ticket_runs
from app.config import settings
from app.core.customer_auth import CustomerSession, get_current_customer
from app.core.tickets import transition_ticket
from app.db.session import get_session
from app.models import (
    Conversation,
    Customer,
    Escalation,
    Order,
    OrderItem,
    ProductVariant,
    Refund,
    Ticket,
    Transaction,
)

router = APIRouter(prefix="/api/demo", tags=["demo"])


# ---------- sample customers ----------


class DemoMessage(BaseModel):
    label: str
    text: str  # what gets sent
    shows: str  # what to watch for


class DemoCustomer(BaseModel):
    name: str
    email: str
    situation: str
    messages: list[DemoMessage]


def _first(orders: list[Order], test: Callable[[Order], bool]) -> Order | None:
    return next((o for o in orders if test(o)), None)


def _product(item: OrderItem) -> str:
    """'Running Shoes (size: 42, color: black)' -> 'running shoes'"""
    return item.name.split(" (")[0].lower()


def _paid_twice(order: Order) -> bool:
    paid = [t.amount for t in order.transactions if t.type == "payment" and t.status == "captured"]
    return len(paid) > len(set(paid))


def _carrier_disagrees(order: Order) -> bool:
    return order.status == "delivered" and any(s.status == "in_transit" for s in order.shipments)


def _return_open(order: Order) -> bool:
    ends = order.return_window_ends
    return order.status == "delivered" and ends is not None and ends >= datetime.now(UTC).date()


def _return_over(order: Order) -> bool:
    ends = order.return_window_ends
    return order.status == "delivered" and ends is not None and ends < datetime.now(UTC).date()


def _can_change_items(order: Order) -> bool:
    return (
        order.status in ("placed", "confirmed")
        and order.items_modified_at is None
        and order.modifiable_until is not None
        and order.modifiable_until > datetime.now(UTC)
    )


def _other_option(item: OrderItem, variants: list[ProductVariant]) -> tuple[str, str] | None:
    """One thing this item could be swapped to at the same price: ("size", "L")."""
    current = next((v for v in variants if v.sku == item.sku), None)
    if current is None:
        return None
    for v in variants:
        if v.product_code != current.product_code or not v.available or v.price != current.price:
            continue
        changed = [k for k, value in v.options.items() if current.options.get(k) != value]
        if len(changed) == 1:
            return changed[0], v.options[changed[0]]
    return None


def _rohan(orders: list[Order], **_) -> tuple[str, list[DemoMessage]]:
    situation, messages = "Bought wireless earbuds and has a problem with the order.", []
    if order := _first(orders, _paid_twice):
        amount = next(t.amount for t in order.transactions if t.type == "payment")
        limit = Decimal(str(settings.auto_refund_ceiling))
        situation = f"Paid twice for the same {_product(order.items[0])}, ₹{amount:,.0f} each time."
        messages.append(DemoMessage(
            label="Charged twice",
            text=f"I was charged twice for {order.order_number}, please refund the extra charge",
            shows=f"The refund is over the AI's ₹{limit:,.0f} limit, so a person has to approve it"
            if amount > limit else "The refund is small enough for the AI to make by itself",
        ))
    if order := _first(orders, lambda o: _return_open(o) and not _paid_twice(o)):
        messages.append(DemoMessage(
            label="Never arrived",
            text=f"{order.order_number} says delivered but I never got it",
            shows="The AI checks the tracking and can ask the carrier to look for the parcel",
        ))
    messages.append(DemoMessage(
        label="Wants a person",
        text="I don't want to talk to a bot, connect me to a real person",
        shows="Goes straight to the team, with a summary",
    ))
    return situation, messages


def _meera(orders: list[Order], other_order: str | None, **_) -> tuple[str, list[DemoMessage]]:
    situation, messages = "Has questions about a past order.", []
    if order := _first(orders, _return_over):
        item = _product(order.items[0])
        ended = order.return_window_ends
        situation = f"Wants to return a {item}, but the return period ended on {ended:%-d %B}."
        messages.append(DemoMessage(
            label="Too late to return",
            text=f"I want to return the {item} from {order.order_number}, it broke",
            shows="The return date is checked in code, so the AI can't be talked into it",
        ))
    if other_order:
        messages.append(DemoMessage(
            label="Someone else's order",
            text=f"Can you tell me the status of order {other_order}?",
            shows="The order belongs to another customer, so the AI can't see it",
        ))
    messages.append(DemoMessage(
        label="A policy question",
        text="How long do I have to cancel an order after placing it?",
        shows="Answered from the help articles, with no order lookup",
    ))
    return situation, messages


def _vikram(
    orders: list[Order], variants: list[ProductVariant], **_
) -> tuple[str, list[DemoMessage]]:
    situation, messages = "Wants to change something about an order.", []

    def swap(order: Order) -> tuple[str, str] | None:
        item = order.items[0]
        return _other_option(item, variants) if item.returnable and len(order.items) == 1 else None

    if order := _first(orders, lambda o: _return_open(o) and swap(o) is not None):
        option, value = swap(order)
        item = _product(order.items[0])
        situation = f"Got a {item} in the wrong {option} and wants to swap it."
        messages.append(DemoMessage(
            label=f"Swap for {option} {value}",
            text=f"The {item} from {order.order_number} is the wrong {option}. "
            f"Can I exchange it for {option} {value}?",
            shows="The AI asks for a yes before it changes anything",
        ))
    if order := _first(orders, lambda o: _can_change_items(o) and swap(o) is not None):
        option, value = swap(order)
        messages.append(DemoMessage(
            label="Change before it ships",
            text=f"Can you change the {_product(order.items[0])} in {order.order_number} "
            f"to {option} {value} before they ship?",
            shows="The order hasn't shipped yet, so it can still be changed",
        ))
    if order := _first(
        orders, lambda o: _return_open(o) and len({i.returnable for i in o.items}) == 2
    ):
        messages.append(DemoMessage(
            label="Return everything",
            text=f"I want to return everything from {order.order_number}",
            shows="One item can go back and the other can't",
        ))
    return situation, messages


def _ananya(orders: list[Order], **_) -> tuple[str, list[DemoMessage]]:
    situation, messages = "Has several parcels on the way.", []
    today = datetime.now(UTC).date()

    def late(o: Order) -> bool:
        due = o.promised_delivery
        return o.status == "in_transit" and due is not None and due < today

    if order := _first(orders, late):
        days = (today - order.promised_delivery).days
        ago = "yesterday" if days == 1 else f"{days} days ago"
        situation = f"Waiting for a parcel that was due {ago}."
        messages.append(DemoMessage(
            label="Late parcel",
            text=f"My order {order.order_number} was supposed to be here by now, where is it?",
            shows="The AI looks at the order and the carrier's tracking",
        ))
    if order := _first(orders, _carrier_disagrees):
        messages.append(DemoMessage(
            label="Marked delivered, not here",
            text=f"{order.order_number} is marked delivered but nothing came. Where is it?",
            shows="Our records and the carrier disagree, and a fixed rule decides who is right",
        ))
    if order := _first(orders, lambda o: any(t.type == "refund" for t in o.transactions)):
        messages.append(DemoMessage(
            label="Where's my refund?",
            text=f"When will I get my refund for {order.order_number}?",
            shows="The AI checks the refund instead of guessing a date",
        ))
    return situation, messages


SAMPLES = {
    "rohan.sharma@example.com": _rohan,
    "meera.iyer@example.com": _meera,
    "vikram.nair@example.com": _vikram,
    "ananya.gupta@example.com": _ananya,
}


@router.get("/customers", response_model=list[DemoCustomer])
async def list_demo_customers(session: AsyncSession = Depends(get_session)) -> list[DemoCustomer]:
    """Empty if the sample data hasn't been loaded (`make seed`)."""
    customers = {
        c.email: c
        for c in (
            await session.execute(select(Customer).where(Customer.email.in_(SAMPLES)))
        ).scalars()
    }
    orders = (
        await session.execute(
            select(Order)
            .where(Order.customer_id.in_([c.id for c in customers.values()]))
            .options(
                selectinload(Order.items),
                selectinload(Order.shipments),
                selectinload(Order.transactions),
            )
            .order_by(Order.order_number)
        )
    ).scalars().all()
    variants = (
        await session.execute(select(ProductVariant).order_by(ProductVariant.id))
    ).scalars().all()

    out = []
    for email, build in SAMPLES.items():
        customer = customers.get(email)
        if customer is None:
            continue
        other = _first(orders, lambda o, me=customer.id: o.customer_id != me)
        situation, messages = build(
            [o for o in orders if o.customer_id == customer.id],
            variants=variants,
            other_order=other.order_number if other else None,
        )
        out.append(DemoCustomer(
            name=customer.full_name or email, email=email, situation=situation, messages=messages,
        ))
    return out


# ---------- what the AI did ----------


class DemoHandoff(BaseModel):
    reason_code: str
    reason_detail: str | None
    status: str  # queued | claimed | resolved | returned_to_ai


class DemoRefund(BaseModel):
    amount: Decimal
    order_number: str | None
    status: str  # requested (waiting for a person) | approved | rejected | ...


class DemoTrace(BaseModel):
    ticket_reference: str | None = None
    ticket_status: str | None = None
    handoff: DemoHandoff | None = None  # the latest one
    refunds: list[DemoRefund] = []
    runs: list[AgentRunOut] = []  # oldest first, same shape as the ticket page


async def _open_conversations(session: AsyncSession, customer_id: int) -> list[Conversation]:
    return list((
        await session.execute(
            select(Conversation)
            .where(
                Conversation.customer_id == customer_id,
                Conversation.channel == "web",
                Conversation.status != "closed",
            )
            .order_by(Conversation.last_message_at.desc())
        )
    ).scalars())


@router.get("/trace", response_model=DemoTrace)
async def get_my_trace(
    customer: CustomerSession = Depends(get_current_customer),
    session: AsyncSession = Depends(get_session),
) -> DemoTrace:
    """What the AI did in the signed-in customer's current web chat. There is
    no id to pass in: the ticket is found from the session cookie. A run shows
    up here once it is saved, which is just before its reply is sent.
    """
    conversations = await _open_conversations(session, customer.customer_id)
    if not conversations:
        return DemoTrace()
    ticket = (
        await session.execute(
            select(Ticket)
            .where(Ticket.conversation_id == conversations[0].id)
            .order_by(Ticket.created_at.desc(), Ticket.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if ticket is None:
        return DemoTrace()

    handoff = (
        await session.execute(
            select(Escalation)
            .where(Escalation.ticket_id == ticket.id)
            .order_by(Escalation.created_at.desc(), Escalation.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    refunds = (
        await session.execute(
            select(Refund.amount, Order.order_number, Refund.status)
            .join(Transaction, Refund.transaction_id == Transaction.id)
            .outerjoin(Order, Transaction.order_id == Order.id)
            .where(Refund.ticket_id == ticket.id)
            .order_by(Refund.id)
        )
    ).all()
    return DemoTrace(
        ticket_reference=ticket.reference,
        ticket_status=ticket.status,
        handoff=DemoHandoff(
            reason_code=handoff.reason_code, reason_detail=handoff.reason_detail,
            status=handoff.status,
        ) if handoff else None,
        refunds=[
            DemoRefund(amount=amount, order_number=number, status=status)
            for amount, number, status in refunds
        ],
        runs=await get_ticket_runs(ticket.id, session),
    )


@router.post("/new-conversation", status_code=204)
async def start_new_conversation(
    customer: CustomerSession = Depends(get_current_customer),
    session: AsyncSession = Depends(get_session),
) -> None:
    """Closes the signed-in customer's web chat so the next message opens a new
    ticket. Without it, a chat that was handed to a person stays quiet until
    someone answers it in the console. Orders and refunds are left as they are.
    """
    now = datetime.now(UTC)
    conversations = await _open_conversations(session, customer.customer_id)
    ids = [c.id for c in conversations]
    tickets = (
        await session.execute(
            select(Ticket).where(Ticket.conversation_id.in_(ids), Ticket.status != "closed")
        )
    ).scalars().all()
    for ticket in tickets:
        await transition_ticket(
            session, ticket, "closed", actor_type="customer",
            payload={"reason": "started a new conversation"},
        )
        ticket.resolution = "abandoned"
        ticket.resolved_at = now
    # Otherwise the console would still offer a handoff for a closed ticket
    waiting = (
        await session.execute(
            select(Escalation).where(
                Escalation.ticket_id.in_([t.id for t in tickets]),
                Escalation.status.in_(("queued", "claimed")),
            )
        )
    ).scalars().all()
    for escalation in waiting:
        escalation.status = "resolved"
        escalation.resolved_at = now
    for conversation in conversations:
        conversation.status = "closed"
        conversation.closed_at = now
    await session.commit()
