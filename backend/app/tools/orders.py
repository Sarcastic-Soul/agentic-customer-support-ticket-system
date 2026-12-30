from pydantic import BaseModel, Field
from sqlalchemy import func, select

from app.models import Order, OrderItem, Shipment
from app.policy.authorize import Decision, authorize_cancel_order, authorize_return_item
from app.tools.context import ToolContext
from app.tools.registry import register_tool


async def get_order_scoped(ctx: ToolContext, order_number: str) -> Order | None:
    """Every order lookup goes through this - scoped to ctx.customer_id, not
    whatever the model asked for. A request for another customer's order
    number returns nothing, not an error, exactly as if it didn't exist.
    """
    result = await ctx.session.execute(
        select(Order).where(
            Order.order_number == order_number, Order.customer_id == ctx.customer_id
        )
    )
    return result.scalar_one_or_none()


# Fixed, not a choice for the model: given a limit it always asks for 5, and
# then an older order looks like it does not exist.
MAX_LISTED_ORDERS = 20


class ListRecentOrdersArgs(BaseModel):
    pass


class OrderNumberArgs(BaseModel):
    order_number: str = Field(description="Order number, e.g. 'ORD-10432'")


class CancelOrderArgs(BaseModel):
    order_number: str
    reason: str = Field(description="Why the customer wants to cancel")


class ReturnItemArgs(BaseModel):
    order_number: str
    sku: str = Field(description="SKU of the item on the order")


class InitiateReturnArgs(ReturnItemArgs):
    reason: str


@register_tool(
    "list_recent_orders", "List the customer's most recent orders.", ListRecentOrdersArgs
)
async def list_recent_orders(ctx: ToolContext) -> dict:
    result = await ctx.session.execute(
        select(Order)
        .where(Order.customer_id == ctx.customer_id)
        .order_by(Order.placed_at.desc())
        .limit(MAX_LISTED_ORDERS)
    )
    orders = result.scalars().all()
    # item names too, so "the fleece jacket I ordered" can be matched to an
    # order in one call instead of opening every order
    names: dict[int, list[str]] = {o.id: [] for o in orders}
    rows = (
        await ctx.session.execute(
            select(OrderItem.order_id, OrderItem.name)
            .where(OrderItem.order_id.in_(names))
            .order_by(OrderItem.id)
        )
    ).all()
    for order_id, name in rows:
        names[order_id].append(name)
    total = await ctx.session.scalar(
        select(func.count()).select_from(Order).where(Order.customer_id == ctx.customer_id)
    )
    # say when some are left out, or the model takes this for the full list
    # and tells the customer an older order does not exist
    return {
        "older_orders_not_shown": total - len(orders),
        "orders": [
            {
                "order_number": o.order_number,
                "status": o.status,
                "total_amount": str(o.total_amount),
                "placed_at": o.placed_at.isoformat(),
                "items": names[o.id],
            }
            for o in orders
        ]
    }


@register_tool(
    "get_order",
    "Get full detail for one of the customer's own orders by order number.",
    OrderNumberArgs,
)
async def get_order(ctx: ToolContext, order_number: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found", "hint": "ask the customer to confirm the order number"}

    items = (
        await ctx.session.execute(select(OrderItem).where(OrderItem.order_id == order.id))
    ).scalars().all()

    # "Put it back" needs an answer from data too, or the fact-check turns down
    # the true reply ("I can't") for having nothing behind it.
    cancelled = {
        "cancellation_note": (
            "No reason for the cancellation is recorded. The assistant has no way to reopen a "
            "cancelled order. A person on the team can look into why it was cancelled."
        ),
    } if order.status == "cancelled" else {}

    return {
        "order_number": order.order_number,
        "status": order.status,
        **cancelled,
        "total_amount": str(order.total_amount),
        "currency": order.currency,
        "placed_at": order.placed_at.isoformat(),
        "promised_delivery": (
            order.promised_delivery.isoformat() if order.promised_delivery else None
        ),
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
        "items": [
            {
                "sku": i.sku, "name": i.name, "qty": i.qty, "unit_price": str(i.unit_price),
                "returnable": i.returnable,
            }
            for i in items
        ],
        "shipping_address": order.shipping_address,
    }


@register_tool(
    "track_shipment",
    "Get live shipment/tracking status for one of the customer's own orders.",
    OrderNumberArgs,
)
async def track_shipment(ctx: ToolContext, order_number: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}

    shipment = (
        await ctx.session.execute(select(Shipment).where(Shipment.order_id == order.id))
    ).scalar_one_or_none()
    if shipment is None:
        return {"error": "not_yet_shipped", "order_status": order.status}

    return {
        "carrier": shipment.carrier,
        "tracking_no": shipment.tracking_no,
        "status": shipment.status,
        "eta": shipment.eta.isoformat() if shipment.eta else None,
        "last_location": shipment.last_location,
    }


@register_tool(
    "check_cancellation_eligibility",
    "Check whether one of the customer's own orders can still be cancelled.",
    OrderNumberArgs,
)
async def check_cancellation_eligibility(ctx: ToolContext, order_number: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    decision = authorize_cancel_order(order)
    # The deadline itself, so "how long do I have?" is answered from data,
    # not worked out by the model
    return {
        "eligible": decision.decision == Decision.ALLOW, "reason": decision.reason,
        "cancellable_until": (
            order.cancellable_until.isoformat() if order.cancellable_until else None
        ),
    }


@register_tool(
    "request_cancellation",
    "Cancel one of the customer's own orders, if eligible.",
    CancelOrderArgs,
    write=True,
)
async def request_cancellation(ctx: ToolContext, order_number: str, reason: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}

    decision = authorize_cancel_order(order)
    if decision.decision != Decision.ALLOW:
        return {"denied": True, "reason": decision.reason}

    if ctx.propose_only:
        return {"proposed": True, "order_number": order.order_number, "would": "cancel the order"}

    order.status = "cancelled"
    await ctx.session.flush()
    return {"cancelled": True, "order_number": order.order_number}


@register_tool(
    "check_return_eligibility",
    "Check whether a specific item on one of the customer's own orders can be returned.",
    ReturnItemArgs,
)
async def check_return_eligibility(ctx: ToolContext, order_number: str, sku: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    item = (
        await ctx.session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id, OrderItem.sku == sku)
            .order_by(OrderItem.id).limit(1)  # a swap can leave two lines with one SKU
        )
    ).scalar_one_or_none()
    if item is None:
        return {"error": "item_not_found_on_order"}

    decision = authorize_return_item(order, item)
    return {
        "eligible": decision.decision == Decision.ALLOW, "reason": decision.reason,
        "return_window_ends": (
            order.return_window_ends.isoformat() if order.return_window_ends else None
        ),
    }


@register_tool(
    "initiate_return",
    "Start a return for a specific item on one of the customer's own orders, if eligible.",
    InitiateReturnArgs,
    write=True,
)
async def initiate_return(ctx: ToolContext, order_number: str, sku: str, reason: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    item = (
        await ctx.session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id, OrderItem.sku == sku)
            .order_by(OrderItem.id).limit(1)  # a swap can leave two lines with one SKU
        )
    ).scalar_one_or_none()
    if item is None:
        return {"error": "item_not_found_on_order"}

    decision = authorize_return_item(order, item)
    if decision.decision != Decision.ALLOW:
        return {"denied": True, "reason": decision.reason}

    if ctx.propose_only:
        return {
            "proposed": True, "order_number": order.order_number, "sku": sku,
            "would": f"start a return for {sku}",
        }

    # Known limit: the status is for the whole order, not per item, so
    # returning one of three items marks the order as returned.
    order.status = "returned"
    await ctx.session.flush()
    return {"initiated": True, "order_number": order.order_number, "sku": sku}
