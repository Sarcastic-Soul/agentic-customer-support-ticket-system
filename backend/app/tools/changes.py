"""Order changes: swap items on a pending order, exchange delivered items,
change an order's shipping address, change the profile (default) address.

Same shape as the cancel/return tools in orders.py: the write tools check
eligibility with the authorize_* functions in code, then either return what
they *would* do (specialists run with propose_only) or do it (commit node).
Every lookup is scoped to ctx.customer_id.

Money: a swap on a pending order settles the price difference at once with a
transactions row (customer pays, or is refunded) on the chosen payment
method - the order's original one if none is named. An exchange only records
the difference; it settles when the returned item is received, like a return.
"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.models import (
    Customer,
    Order,
    OrderItem,
    OrderItemChange,
    PaymentMethod,
    ProductVariant,
    Transaction,
)
from app.policy.authorize import (
    AuthResult,
    Decision,
    authorize_address,
    authorize_default_address_change,
    authorize_exchange_items,
    authorize_modify_items,
    authorize_modify_order,
    authorize_price_difference,
    authorize_variant_swap,
)
from app.tools.context import ToolContext
from app.tools.orders import get_order_scoped
from app.tools.registry import register_tool

# Prefix of the transaction row a swap creates; the tau2 harness reads it back.
SWAP_TXN_PREFIX = "TXN-MOD-"


class ItemChange(BaseModel):
    sku: str = Field(description="SKU of the item currently on the order")
    new_sku: str = Field(description="SKU of the option to change it to (from get_change_options)")


class ChangeItemsArgs(BaseModel):
    order_number: str
    changes: list[ItemChange] = Field(
        description="Every item to change, all in this one list - an order's items "
        "can only be changed once"
    )
    payment_method_ref: str | None = Field(
        default=None,
        description="Payment method ref to pay or receive the price difference "
        "(from get_change_options). Leave empty to use the order's original one.",
    )


class ChangeOptionsArgs(BaseModel):
    order_number: str = Field(description="Order number, e.g. 'ORD-10432'")
    sku: str | None = Field(
        default=None, description="Only this item on the order; leave empty for all items"
    )


class AddressArgs(BaseModel):
    line1: str
    line2: str = ""
    city: str
    state: str = ""
    postal_code: str
    country: str


class ChangeOrderAddressArgs(AddressArgs):
    order_number: str


def _decision(result: AuthResult) -> bool:
    return result.decision == Decision.ALLOW


def _one_line(address: dict) -> str:
    return ", ".join(v for v in address.values() if v)


def _address_dict(args: dict) -> dict:
    return {
        k: str(args.get(k) or "").strip()
        for k in ("line1", "line2", "city", "state", "postal_code", "country")
    }


async def _variants(ctx: ToolContext, skus: set[str]) -> dict[str, ProductVariant]:
    rows = (
        await ctx.session.execute(select(ProductVariant).where(ProductVariant.sku.in_(skus)))
    ).scalars().all()
    return {v.sku: v for v in rows}


async def _original_payment(ctx: ToolContext, order: Order) -> Transaction | None:
    return (
        await ctx.session.execute(
            select(Transaction)
            .where(Transaction.order_id == order.id, Transaction.type == "payment")
            .order_by(Transaction.id)
            .limit(1)
        )
    ).scalar_one_or_none()


async def _payment_method(ctx: ToolContext, ref: str) -> PaymentMethod | None:
    return (
        await ctx.session.execute(
            select(PaymentMethod).where(
                PaymentMethod.ref == ref, PaymentMethod.customer_id == ctx.customer_id
            )
        )
    ).scalar_one_or_none()


async def _resolve_payment(
    ctx: ToolContext, order: Order, ref: str | None
) -> tuple[PaymentMethod | None, str | None, str | None]:
    """-> (method row if on file, ref used, error). With no ref named the
    order's original payment is used."""
    if ref:
        method = await _payment_method(ctx, ref)
        if method is None:
            return None, None, "that payment method is not on file for this customer"
        return method, method.ref, None
    original = await _original_payment(ctx, order)
    if original is None:
        return None, None, "the order has no payment on record - a payment method is needed"
    method = await _payment_method(ctx, original.gateway_ref) if original.gateway_ref else None
    return method, original.gateway_ref, None


def _txn_method(method: PaymentMethod | None, fallback: str) -> str:
    if method is None:
        return fallback
    return "wallet" if method.kind in ("paypal", "gift_card") else method.kind


async def _plan_changes(
    ctx: ToolContext, order: Order, changes: list[dict], *, exchange: bool
) -> dict:
    """Checks every requested change and works out the price difference.
    -> {"error"/"denied"...} or {"pairs": [(item, old_variant, new_variant)], "difference"}"""
    items = (
        await ctx.session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
        )
    ).scalars().all()
    if not changes:
        return {"denied": True, "reason": "no items were named to change"}
    variants = await _variants(
        ctx, {c["sku"] for c in changes} | {c["new_sku"] for c in changes}
    )
    used: set[int] = set()
    pairs: list[tuple[OrderItem, ProductVariant, ProductVariant]] = []
    difference = Decimal("0")
    for c in changes:
        item = next((i for i in items if i.sku == c["sku"] and i.id not in used), None)
        if item is None:
            return {"error": "item_not_found_on_order", "sku": c["sku"]}
        used.add(item.id)
        if exchange:
            decision = authorize_exchange_items(order, item)
            if not _decision(decision):
                return {"denied": True, "reason": f"{c['sku']}: {decision.reason}"}
        decision = authorize_variant_swap(variants.get(c["sku"]), variants.get(c["new_sku"]))
        if not _decision(decision):
            return {"denied": True, "reason": f"{c['sku']} -> {c['new_sku']}: {decision.reason}"}
        new = variants[c["new_sku"]]
        pairs.append((item, variants[c["sku"]], new))
        difference += (new.price - item.unit_price) * item.qty
    return {"pairs": pairs, "difference": difference}


def _would_text(pairs: list, difference: Decimal, verb: str) -> str:
    moves = ", ".join(f"{item.sku} -> {new.sku} ({new.display_name})" for item, _, new in pairs)
    if difference > 0:
        money = f"customer pays {difference}"
    elif difference < 0:
        money = f"customer is refunded {-difference}"
    else:
        money = "no price difference"
    return f"{verb}: {moves}; {money}"


@register_tool(
    "get_change_options",
    "For one of the customer's own orders: whether its items and address can still "
    "be changed, whether each item can be exchanged, the other options (size, "
    "colour, ...) with prices for each item, and the payment methods on file.",
    ChangeOptionsArgs,
)
async def get_change_options(ctx: ToolContext, order_number: str, sku: str | None = None) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    items = (
        await ctx.session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
        )
    ).scalars().all()
    if sku:
        items = [i for i in items if i.sku == sku]
        if not items:
            return {"error": "item_not_found_on_order"}

    current = await _variants(ctx, {i.sku for i in items})
    codes = {v.product_code for v in current.values()}
    siblings = (
        await ctx.session.execute(
            select(ProductVariant)
            .where(ProductVariant.product_code.in_(codes))
            .order_by(ProductVariant.id)
        )
    ).scalars().all()

    items_dec = authorize_modify_items(order)
    address_dec = authorize_modify_order(order)
    out_items = []
    for i in items:
        exchange_dec = authorize_exchange_items(order, i)
        cur = current.get(i.sku)
        out_items.append({
            "sku": i.sku, "name": i.name, "qty": i.qty, "unit_price": str(i.unit_price),
            "can_exchange": _decision(exchange_dec), "exchange_reason": exchange_dec.reason,
            "options": [
                {
                    "sku": v.sku, "options": v.options, "price": str(v.price),
                    "available": v.available,
                    "price_difference": str((v.price - i.unit_price) * i.qty),
                }
                for v in siblings
                if cur is not None and v.product_code == cur.product_code and v.sku != i.sku
            ],
        })

    methods = (
        await ctx.session.execute(
            select(PaymentMethod).where(PaymentMethod.customer_id == ctx.customer_id)
        )
    ).scalars().all()
    original = await _original_payment(ctx, order)
    if _decision(items_dec):
        guidance = (
            "This order has not shipped (a 'pending' order), so its items CAN be changed "
            "now, even if the customer says 'exchange'. Offer the options with the price "
            "difference, ask which payment method to use, and ask for a clear yes."
        )
    elif order.status == "delivered" and any(i["can_exchange"] for i in out_items):
        guidance = (
            "This order is delivered, so an item that can_exchange CAN be exchanged. "
            "Offer the options with the price difference, ask which payment method to "
            "use, and ask for a clear yes."
        )
    else:
        guidance = "Items on this order cannot be changed or exchanged now: " + items_dec.reason
    return {
        "order_number": order.order_number,
        "status": order.status,
        "guidance": guidance,
        "can_change_items": _decision(items_dec), "change_items_reason": items_dec.reason,
        "can_change_address": _decision(address_dec), "change_address_reason": address_dec.reason,
        "modifiable_until": order.modifiable_until.isoformat() if order.modifiable_until else None,
        "original_payment_method": original.gateway_ref if original else None,
        "payment_methods": [
            {
                "ref": m.ref, "kind": m.kind, "label": m.label,
                "balance": str(m.balance) if m.balance is not None else None,
            }
            for m in methods
        ],
        "items": out_items,
    }


@register_tool(
    "modify_order_items",
    "Change items on one of the customer's own orders that has NOT shipped yet, each to "
    "another option of the same product (size, colour, ...). Items can only be changed "
    "ONCE per order, so put every change in one call. The price difference is charged "
    "or refunded to the chosen payment method.",
    ChangeItemsArgs,
    write=True,
)
async def modify_order_items(
    ctx: ToolContext, order_number: str, changes: list[dict], payment_method_ref: str | None = None
) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    decision = authorize_modify_items(order)
    if not _decision(decision):
        return {"denied": True, "order_number": order.order_number, "reason": decision.reason}

    plan = await _plan_changes(ctx, order, changes, exchange=False)
    if "pairs" not in plan:
        return {**plan, "order_number": order.order_number}
    pairs, difference = plan["pairs"], plan["difference"]

    method, ref, error = await _resolve_payment(ctx, order, payment_method_ref)
    if error and difference != 0:
        return {"denied": True, "order_number": order.order_number, "reason": error}
    decision = authorize_price_difference(difference, method)
    if not _decision(decision):
        return {"denied": True, "order_number": order.order_number, "reason": decision.reason}

    if ctx.propose_only:
        return {
            "proposed": True, "order_number": order.order_number,
            "price_difference": str(difference), "payment_method_ref": ref,
            "would": _would_text(pairs, difference, "change items"),
        }

    now = datetime.now(UTC)
    moves = [{"from": item.sku, "to": new.sku} for item, _, new in pairs]
    for item, _, new in pairs:
        ctx.session.add(OrderItemChange(
            order_id=order.id, ticket_id=ctx.ticket_id or None, kind="modify",
            old_sku=item.sku, new_sku=new.sku, old_price=item.unit_price,
            new_price=new.price, payment_method_ref=ref,
        ))
        item.sku, item.name, item.unit_price = new.sku, new.display_name, new.price
    order.total_amount = order.total_amount + difference
    order.items_modified_at = now
    txn_ref = None
    if difference != 0:
        original = await _original_payment(ctx, order)
        txn_ref = f"{SWAP_TXN_PREFIX}{uuid4().hex[:10].upper()}"
        ctx.session.add(Transaction(
            txn_ref=txn_ref, order_id=order.id, customer_id=ctx.customer_id,
            type="payment" if difference > 0 else "refund",
            method=_txn_method(method, original.method if original else "card"),
            amount=abs(difference), currency=order.currency,
            status="captured" if difference > 0 else "refund_initiated",
            gateway_ref=ref, created_at=now,
            settled_at=now if difference > 0 else None,
        ))
        if method is not None and method.balance is not None:
            method.balance = method.balance - difference
    await ctx.session.flush()
    return {
        "modified": True, "order_number": order.order_number, "changes": moves,
        "price_difference": str(difference), "payment_method_ref": ref,
        "transaction_ref": txn_ref, "new_order_total": str(order.total_amount),
    }


@register_tool(
    "exchange_order_items",
    "Exchange items on one of the customer's own DELIVERED orders for another option of "
    "the same product (size, colour, ...), within the return window and only for "
    "returnable items. Only once per order, so put every item in one call. The price "
    "difference is settled when the returned items are received.",
    ChangeItemsArgs,
    write=True,
)
async def exchange_order_items(
    ctx: ToolContext, order_number: str, changes: list[dict], payment_method_ref: str | None = None
) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}

    plan = await _plan_changes(ctx, order, changes, exchange=True)
    if "pairs" not in plan:
        return {**plan, "order_number": order.order_number}
    pairs, difference = plan["pairs"], plan["difference"]

    method, ref, error = await _resolve_payment(ctx, order, payment_method_ref)
    if error and difference != 0:
        return {"denied": True, "order_number": order.order_number, "reason": error}
    decision = authorize_price_difference(difference, method)
    if not _decision(decision):
        return {"denied": True, "order_number": order.order_number, "reason": decision.reason}

    if ctx.propose_only:
        return {
            "proposed": True, "order_number": order.order_number,
            "price_difference": str(difference), "payment_method_ref": ref,
            "would": _would_text(pairs, difference, "exchange items"),
        }

    for item, _, new in pairs:
        ctx.session.add(OrderItemChange(
            order_id=order.id, ticket_id=ctx.ticket_id or None, kind="exchange",
            old_sku=item.sku, new_sku=new.sku, old_price=item.unit_price,
            new_price=new.price, payment_method_ref=ref,
        ))
    # Whole-order status, like returns: a real system would track it per line.
    order.status = "exchange_requested"
    await ctx.session.flush()
    return {
        "exchange_requested": True, "order_number": order.order_number,
        "exchanges": [{"from": item.sku, "to": new.sku} for item, _, new in pairs],
        "price_difference": str(difference), "payment_method_ref": ref,
        "note": "the price difference is settled when the returned items are received",
    }


@register_tool(
    "change_order_address",
    "Change the shipping address of one of the customer's own orders that has NOT "
    "shipped yet.",
    ChangeOrderAddressArgs,
    write=True,
)
async def change_order_address(ctx: ToolContext, order_number: str, **address) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    new_address = _address_dict(address)
    for decision in (authorize_modify_order(order), authorize_address(new_address)):
        if not _decision(decision):
            return {"denied": True, "order_number": order.order_number, "reason": decision.reason}

    if ctx.propose_only:
        return {
            "proposed": True, "order_number": order.order_number,
            "would": "change the shipping address to " + _one_line(new_address),
        }
    order.shipping_address = new_address
    await ctx.session.flush()
    return {"changed": True, "order_number": order.order_number, "address": new_address}


@register_tool(
    "change_default_address",
    "Change the default address on the customer's own profile (not any one order).",
    AddressArgs,
    write=True,
)
async def change_default_address(ctx: ToolContext, **address) -> dict:
    customer = await ctx.session.get(Customer, ctx.customer_id)
    if customer is None:
        return {"error": "customer_not_found"}
    new_address = _address_dict(address)
    decision = authorize_default_address_change(customer, new_address)
    if not _decision(decision):
        return {"denied": True, "reason": decision.reason}
    if ctx.propose_only:
        return {
            "proposed": True,
            "would": "change the profile address to " + _one_line(new_address),
        }
    customer.default_address = new_address
    await ctx.session.flush()
    return {"changed": True, "address": new_address}


