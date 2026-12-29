"""Builders the tool tests share: a customer with an order, and a tool call."""

import itertools
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from app.models import (
    Customer,
    Order,
    OrderItem,
    PaymentMethod,
    ProductVariant,
    Shipment,
    Ticket,
    Transaction,
)
from app.tools.context import ToolContext
from app.tools.registry import execute_tool, get_tool_spec

NOW = datetime.now(UTC)
HOUR = timedelta(hours=1)
SHIRT = "TST-SHIRT-M"
_number = itertools.count(1)


async def make_customer(session, **kwargs) -> Customer:
    n = next(_number)
    customer = Customer(
        **{"full_name": f"Shop Test {n}", "email": f"shop-{n}@example.com", "verified": True}
        | kwargs
    )
    session.add(customer)
    await session.flush()
    return customer


async def make_order(
    session, *, price="50.00", payments=1, returnable=True, parcel=None, customer=None, **kwargs
) -> Order:
    """A paid order of one shirt. payments=2 is a double charge."""
    n = next(_number)
    customer = customer or await make_customer(session)
    order = Order(**{
        "order_number": f"ORD-SHOP-{n}", "customer_id": customer.id, "status": "confirmed",
        "total_amount": Decimal(price), "placed_at": NOW, "modifiable_until": NOW + 5 * HOUR,
        "shipping_address": {
            "line1": "1 Old St", "city": "Pune", "postal_code": "411001", "country": "IN",
        },
    } | kwargs)
    session.add(order)
    await session.flush()
    session.add(OrderItem(
        order_id=order.id, sku=SHIRT, name="Test Shirt", qty=1, unit_price=Decimal(price),
        returnable=returnable,
    ))
    for i in range(payments):
        session.add(Transaction(
            txn_ref=f"TXN-SHOP-{n}-{i}", order_id=order.id, customer_id=customer.id,
            type="payment", method="card", amount=Decimal(price), status="captured",
            gateway_ref=f"PM-SHOP-{n}", created_at=NOW,
        ))
    session.add(PaymentMethod(
        customer_id=customer.id, ref=f"PM-SHOP-{n}", kind="card", label="card",
    ))
    if parcel:
        session.add(Shipment(
            order_id=order.id, carrier="Ekart", tracking_no=f"TRK-{n}", status=parcel, events=[],
        ))
    await session.flush()
    return order


def payment_of(order: Order) -> str:
    return f"TXN-{order.order_number.removeprefix('ORD-')}-0"


async def add_variants(session) -> None:
    for sku, product, size, price, available in [
        ("TST-SHIRT-S", "TST-SHIRT", "S", "50.00", True),
        (SHIRT, "TST-SHIRT", "M", "50.00", True),
        ("TST-SHIRT-L", "TST-SHIRT", "L", "60.00", True),
        ("TST-SHIRT-XS", "TST-SHIRT", "XS", "40.00", True),
        ("TST-SHIRT-XXL", "TST-SHIRT", "XXL", "70.00", False),
        ("TST-SHOE-1", "TST-SHOE", "42", "50.00", True),
    ]:
        session.add(ProductVariant(
            sku=sku, product_code=product, product_name=product, options={"size": size},
            price=Decimal(price), available=available,
        ))
    await session.flush()


async def call(session, customer_id: int, tool: str, args: dict, **context) -> dict:
    """Run a tool the way the agent does: checked arguments, policy, a log row."""
    ticket = Ticket(reference=f"T-SHOP-{next(_number)}", customer_id=customer_id, channel="web")
    session.add(ticket)
    await session.flush()
    ctx = ToolContext(
        session=session, customer_id=customer_id, ticket_id=ticket.id, run_id=0, **context
    )
    return await execute_tool(get_tool_spec(tool), ctx, args)
