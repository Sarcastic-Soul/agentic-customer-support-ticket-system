"""Order changes: item swaps, exchanges, address changes. Eligibility comes
from data (status, deadlines, variant rows, flags) and is checked in code by
the tool wrapper - these tests pin each allow and deny.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from app.agent.nodes.hard_route import hard_route_node
from app.models import (
    Customer,
    Order,
    OrderItem,
    OrderItemChange,
    PaymentMethod,
    ProductVariant,
    Ticket,
    Transaction,
)
from app.policy.conflicts import reconcile
from app.seed.data import build_orders, build_variants
from app.tools.context import ToolContext
from app.tools.registry import execute_tool, get_tool_spec

HOURS = timedelta(hours=1)


async def _customer(session, key, verified=True) -> Customer:
    c = Customer(full_name=f"Test {key}", email=f"{key}@example.com", verified=verified)
    session.add(c)
    await session.flush()
    return c


async def _variants(session, code="TST-SHIRT"):
    rows = [
        ("S", "50.00", True),
        ("M", "50.00", True),
        ("L", "60.00", True),
        ("XS", "40.00", True),
        ("XXL", "70.00", False),
    ]
    for size, price, avail in rows:
        session.add(
            ProductVariant(
                sku=f"{code}-{size}",
                product_code=code,
                product_name="Test Shirt",
                options={"size": size},
                price=Decimal(price),
                available=avail,
            )
        )
    session.add(
        ProductVariant(
            sku="TST-SHOE-1",
            product_code="TST-SHOE",
            product_name="Test Shoe",
            options={"size": "42"},
            price=Decimal("50.00"),
            available=True,
        )
    )
    await session.flush()


async def _order(
    session,
    customer,
    *,
    status="confirmed",
    sku="TST-SHIRT-M",
    price="50.00",
    modifiable=True,
    returnable=True,
    window_days=None,
    **kwargs,
) -> Order:
    order = Order(
        order_number=f"ORD-T{customer.id}{status[:2]}{abs(hash(str(kwargs))) % 999}",
        customer_id=customer.id,
        status=status,
        total_amount=Decimal(price),
        placed_at=datetime.now(UTC),
        modifiable_until=datetime.now(UTC) + 5 * HOURS if modifiable else None,
        return_window_ends=(
            (datetime.now(UTC) + timedelta(days=window_days)).date()
            if window_days is not None
            else None
        ),
        shipping_address={
            "line1": "1 Old St",
            "city": "Pune",
            "postal_code": "411001",
            "country": "IN",
        },
        **kwargs,
    )
    session.add(order)
    await session.flush()
    session.add(
        OrderItem(
            order_id=order.id,
            sku=sku,
            name="Test Shirt",
            qty=1,
            unit_price=Decimal(price),
            returnable=returnable,
        )
    )
    session.add(
        Transaction(
            txn_ref=f"TXN-T{order.id}",
            order_id=order.id,
            customer_id=customer.id,
            type="payment",
            method="card",
            amount=Decimal(price),
            status="captured",
            gateway_ref=f"TST-PM-{customer.id}",
            created_at=datetime.now(UTC),
        )
    )
    session.add(
        PaymentMethod(
            customer_id=customer.id, ref=f"TST-PM-{customer.id}", kind="card", label="card"
        )
    )
    await session.flush()
    return order


async def _call(session, customer, tool, args, propose=False):
    ticket = Ticket(reference=f"T-CHG-{customer.id}", customer_id=customer.id, channel="web")
    existing = (
        await session.execute(select(Ticket).where(Ticket.reference == ticket.reference))
    ).scalar_one_or_none()
    if existing is None:
        session.add(ticket)
        await session.flush()
    else:
        ticket = existing
    ctx = ToolContext(
        session=session,
        customer_id=customer.id,
        ticket_id=ticket.id,
        run_id=0,
        propose_only=propose,
    )
    return await execute_tool(get_tool_spec(tool), ctx, args)


async def test_swap_charges_difference_and_updates_order(session):
    c = await _customer(session, "swap-ok")
    await _variants(session)
    order = await _order(session, c)

    res = await _call(
        session,
        c,
        "modify_order_items",
        {
            "order_number": order.order_number,
            "changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}],
        },
    )

    assert res["modified"] is True and res["price_difference"] == "10.00"
    assert res["changes"] == [{"from": "TST-SHIRT-M", "to": "TST-SHIRT-L"}]
    await session.refresh(order)
    assert order.items_modified_at is not None
    assert order.total_amount == Decimal("60.00")
    item = (
        await session.execute(select(OrderItem).where(OrderItem.order_id == order.id))
    ).scalar_one()
    assert (item.sku, item.unit_price) == ("TST-SHIRT-L", Decimal("60.00"))
    txn = (
        await session.execute(
            select(Transaction).where(Transaction.txn_ref == res["transaction_ref"])
        )
    ).scalar_one()
    assert (txn.type, txn.amount, txn.status) == ("payment", Decimal("10.00"), "captured")
    changes = (
        (await session.execute(select(OrderItemChange).where(OrderItemChange.order_id == order.id)))
        .scalars()
        .all()
    )
    assert [(x.kind, x.old_sku, x.new_sku) for x in changes] == [
        ("modify", "TST-SHIRT-M", "TST-SHIRT-L")
    ]


async def test_swap_to_cheaper_refunds_difference(session):
    c = await _customer(session, "swap-cheaper")
    await _variants(session)
    order = await _order(session, c)

    res = await _call(
        session,
        c,
        "modify_order_items",
        {
            "order_number": order.order_number,
            "changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-XS"}],
        },
    )

    assert res["price_difference"] == "-10.00"
    txn = (
        await session.execute(
            select(Transaction).where(Transaction.txn_ref == res["transaction_ref"])
        )
    ).scalar_one()
    assert (txn.type, txn.amount, txn.status) == ("refund", Decimal("10.00"), "refund_initiated")


async def test_swap_proposal_writes_nothing(session):
    c = await _customer(session, "swap-propose")
    await _variants(session)
    order = await _order(session, c)

    res = await _call(
        session,
        c,
        "modify_order_items",
        {
            "order_number": order.order_number,
            "changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}],
        },
        propose=True,
    )

    assert res["proposed"] is True
    await session.refresh(order)
    assert order.items_modified_at is None and order.total_amount == Decimal("50.00")


async def test_swap_denials(session):
    c = await _customer(session, "swap-deny")
    await _variants(session)
    base = await _order(session, c)

    async def swap(order_number, new_sku, sku="TST-SHIRT-M", **extra):
        return await _call(
            session,
            c,
            "modify_order_items",
            {
                "order_number": order_number,
                "changes": [{"sku": sku, "new_sku": new_sku}],
                **extra,
            },
        )

    assert "not available" in (await swap(base.order_number, "TST-SHIRT-XXL"))["reason"]
    assert "same product" in (await swap(base.order_number, "TST-SHOE-1"))["reason"]
    assert "does not exist" in (await swap(base.order_number, "NOPE"))["reason"]
    assert (
        "not on file"
        in (await swap(base.order_number, "TST-SHIRT-L", payment_method_ref="PM-X"))["reason"]
    )
    assert (await swap(base.order_number, "TST-SHIRT-L", sku="NOPE"))[
        "error"
    ] == "item_not_found_on_order"

    # second change on the same order is refused, and so is cancelling it
    ok = await swap(base.order_number, "TST-SHIRT-L")
    assert ok["modified"] is True
    again = await swap(base.order_number, "TST-SHIRT-S", sku="TST-SHIRT-L")
    assert "already changed once" in again["reason"]


async def test_swap_denied_when_shipped_or_window_passed(session):
    c = await _customer(session, "swap-shipped")
    await _variants(session)
    shipped = await _order(session, c, status="shipped")
    args = {"changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}]}
    res = await _call(
        session, c, "modify_order_items", {**args, "order_number": shipped.order_number}
    )
    assert res["denied"] is True and "shipped" in res["reason"]

    c2 = await _customer(session, "swap-late")
    late = await _order(session, c2, modifiable=False)
    res = await _call(
        session, c2, "modify_order_items", {**args, "order_number": late.order_number}
    )
    assert res["denied"] is True and "window" in res["reason"]


async def test_swap_gift_card_must_cover_difference(session):
    c = await _customer(session, "swap-gift")
    await _variants(session)
    order = await _order(session, c)
    session.add(
        PaymentMethod(
            customer_id=c.id,
            ref="TST-GIFT-LOW",
            kind="gift_card",
            label="gift",
            balance=Decimal("5.00"),
        )
    )
    session.add(
        PaymentMethod(
            customer_id=c.id,
            ref="TST-GIFT-OK",
            kind="gift_card",
            label="gift",
            balance=Decimal("25.00"),
        )
    )
    await session.flush()
    args = {
        "order_number": order.order_number,
        "changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}],
    }

    low = await _call(
        session, c, "modify_order_items", {**args, "payment_method_ref": "TST-GIFT-LOW"}
    )
    assert low["denied"] is True and "balance" in low["reason"]

    ok = await _call(
        session, c, "modify_order_items", {**args, "payment_method_ref": "TST-GIFT-OK"}
    )
    assert ok["modified"] is True
    gift = (
        await session.execute(select(PaymentMethod).where(PaymentMethod.ref == "TST-GIFT-OK"))
    ).scalar_one()
    assert gift.balance == Decimal("15.00")


async def test_cancel_denied_after_items_changed(session):
    c = await _customer(session, "cancel-after-swap")
    await _variants(session)
    order = await _order(
        session,
        c,
        cancellable_until=datetime.now(UTC) + 5 * HOURS,
        items_modified_at=datetime.now(UTC),
    )
    res = await _call(
        session,
        c,
        "request_cancellation",
        {"order_number": order.order_number, "reason": "no longer needed"},
    )
    assert res["denied"] is True and "already changed" in res["reason"]


async def test_other_customers_order_is_not_found_for_every_new_tool(session):
    owner = await _customer(session, "chg-owner")
    stranger = await _customer(session, "chg-stranger")
    await _variants(session)
    order = await _order(session, owner)
    changes = [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}]
    addr = {"line1": "x", "city": "y", "postal_code": "1", "country": "IN"}

    for tool, args in [
        ("get_change_options", {"order_number": order.order_number}),
        ("modify_order_items", {"order_number": order.order_number, "changes": changes}),
        ("exchange_order_items", {"order_number": order.order_number, "changes": changes}),
        ("change_order_address", {"order_number": order.order_number, **addr}),
    ]:
        res = await _call(session, stranger, tool, args)
        assert res == {"error": "order_not_found"}, tool


async def test_exchange_allowed_in_window_and_marks_order(session):
    c = await _customer(session, "ex-ok")
    await _variants(session)
    order = await _order(session, c, status="delivered", modifiable=False, window_days=3)

    res = await _call(
        session,
        c,
        "exchange_order_items",
        {
            "order_number": order.order_number,
            "changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}],
        },
    )

    assert res["exchange_requested"] is True and res["price_difference"] == "10.00"
    await session.refresh(order)
    assert order.status == "exchange_requested"
    # exchanges settle on receipt: no money row yet, item row untouched
    assert (
        await session.execute(select(Transaction).where(Transaction.order_id == order.id))
    ).scalars().all().__len__() == 1
    # once only: the order is no longer 'delivered'
    again = await _call(
        session,
        c,
        "exchange_order_items",
        {
            "order_number": order.order_number,
            "changes": [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-S"}],
        },
    )
    assert again["denied"] is True


async def test_exchange_denials(session):
    c = await _customer(session, "ex-deny")
    await _variants(session)
    changes = [{"sku": "TST-SHIRT-M", "new_sku": "TST-SHIRT-L"}]

    closed = await _order(session, c, status="delivered", modifiable=False, window_days=-3)
    res = await _call(
        session,
        c,
        "exchange_order_items",
        {"order_number": closed.order_number, "changes": changes},
    )
    assert "return window" in res["reason"]

    c2 = await _customer(session, "ex-final")
    final = await _order(
        session, c2, status="delivered", modifiable=False, window_days=3, returnable=False
    )
    res = await _call(
        session,
        c2,
        "exchange_order_items",
        {"order_number": final.order_number, "changes": changes},
    )
    assert "non-returnable" in res["reason"]

    c3 = await _customer(session, "ex-pending")
    pending = await _order(session, c3)
    res = await _call(
        session,
        c3,
        "exchange_order_items",
        {"order_number": pending.order_number, "changes": changes},
    )
    assert res["denied"] is True and "delivered" in res["reason"]


async def test_return_denied_unless_delivered(session):
    c = await _customer(session, "ret-status")
    await _variants(session)
    order = await _order(session, c, status="exchange_requested", modifiable=False, window_days=3)
    res = await _call(
        session,
        c,
        "initiate_return",
        {"order_number": order.order_number, "sku": "TST-SHIRT-M", "reason": "x"},
    )
    assert res["denied"] is True and "delivered" in res["reason"]


async def test_change_order_address(session):
    c = await _customer(session, "addr-ok")
    await _variants(session)
    order = await _order(session, c)
    new = {"line1": "9 New Rd", "city": "Delhi", "postal_code": "110001", "country": "IN"}

    res = await _call(
        session, c, "change_order_address", {"order_number": order.order_number, **new}
    )
    assert res["changed"] is True
    await session.refresh(order)
    assert order.shipping_address["city"] == "Delhi"

    shipped = await _order(session, await _customer(session, "addr-shipped"), status="shipped")
    owner = await session.get(Customer, shipped.customer_id)
    res = await _call(
        session, owner, "change_order_address", {"order_number": shipped.order_number, **new}
    )
    assert res["denied"] is True and "shipped" in res["reason"]

    res = await _call(
        session,
        c,
        "change_order_address",
        {"order_number": order.order_number, **{**new, "city": " "}},
    )
    assert res["denied"] is True and "city" in res["reason"]


async def test_change_default_address_needs_verified_account(session):
    new = {"line1": "9 New Rd", "city": "Delhi", "postal_code": "110001", "country": "IN"}
    ok = await _customer(session, "profile-ok")
    res = await _call(session, ok, "change_default_address", new)
    assert res["changed"] is True
    await session.refresh(ok)
    assert ok.default_address["city"] == "Delhi"

    unverified = await _customer(session, "profile-unverified", verified=False)
    res = await _call(session, unverified, "change_default_address", new)
    assert res["denied"] is True and "not verified" in res["reason"]
    await session.refresh(unverified)
    assert unverified.default_address is None

    res = await _call(session, ok, "change_default_address", {**new, "postal_code": ""})
    assert res["denied"] is True


async def test_get_change_options_lists_siblings_and_eligibility(session):
    c = await _customer(session, "opts")
    await _variants(session)
    order = await _order(session, c)

    res = await _call(session, c, "get_change_options", {"order_number": order.order_number})

    assert res["can_change_items"] is True and res["can_change_address"] is True
    (item,) = res["items"]
    skus = {o["sku"]: o for o in item["options"]}
    assert "TST-SHIRT-M" not in skus and "TST-SHOE-1" not in skus
    assert skus["TST-SHIRT-XXL"]["available"] is False
    assert skus["TST-SHIRT-L"]["price_difference"] == "10.00"
    assert item["can_exchange"] is False  # not delivered
    assert res["original_payment_method"] == f"TST-PM-{c.id}"


# --- conflicts -------------------------------------------------------------


def _proposal(tool, order_number, **args):
    return {
        "tool": tool,
        "args": {"order_number": order_number, **args},
        "result": {"proposed": True, "order_number": order_number},
    }


def _report(agent, *proposals):
    return {
        "agent": agent,
        "tool_results": [],
        "proposals": [{**p, "agent": agent, "id": f"{agent}:{i}"} for i, p in enumerate(proposals)],
        "note": None,
        "tool_calls": len(proposals),
        "budget": 3,
    }


def test_cancel_wins_over_item_change_and_address_change():
    res = reconcile(
        [
            _report(
                "orders",
                _proposal("request_cancellation", "ORD-1"),
                _proposal("modify_order_items", "ORD-1"),
                _proposal("change_order_address", "ORD-1"),
            )
        ],
        refund_ceiling=Decimal("1000"),
    )
    assert [p["tool"] for p in res.commit] == ["request_cancellation"]
    assert {c["rule"] for c in res.conflicts} == {
        "cancel_over_item_change",
        "cancel_over_address_change",
    }
    assert res.escalate is None


def test_item_change_and_address_change_on_one_order_both_commit():
    res = reconcile(
        [
            _report(
                "orders",
                _proposal("modify_order_items", "ORD-1"),
                _proposal("change_order_address", "ORD-1"),
            )
        ],
        refund_ceiling=Decimal("1000"),
    )
    assert [p["tool"] for p in res.commit] == ["modify_order_items", "change_order_address"]
    assert res.conflicts == []


def test_exchange_and_return_on_one_order_escalate():
    res = reconcile(
        [
            _report("orders", _proposal("exchange_order_items", "ORD-1")),
            _report("logistics", _proposal("initiate_return", "ORD-1", sku="S")),
        ],
        refund_ceiling=Decimal("1000"),
    )
    assert res.escalate == ("agent_conflict", "P2") and res.commit == []


def test_investigation_wins_over_exchange():
    res = reconcile(
        [
            _report("logistics", _proposal("open_carrier_investigation", "ORD-1")),
            _report("orders", _proposal("exchange_order_items", "ORD-1")),
        ],
        refund_ceiling=Decimal("1000"),
    )
    assert [p["tool"] for p in res.commit] == ["open_carrier_investigation"]
    assert res.conflicts[0]["rule"] == "investigation_before_exchange"


def test_same_exchange_from_two_specialists_runs_once():
    res = reconcile(
        [
            _report("orders", _proposal("exchange_order_items", "ORD-1")),
            _report("logistics", _proposal("exchange_order_items", "ORD-1")),
        ],
        refund_ceiling=Decimal("1000"),
    )
    assert len(res.commit) == 1 and res.conflicts[0]["rule"] == "same_action_once"


# --- hard_route: an order number means look it up, not ask -------------------


def _state(message, intent, conf=0.47, history=()):
    return {
        "latest_message": message,
        "intent": intent,
        "secondary_intent": None,
        "intent_confidence": conf,
        "ai_turns": 0,
        "clarifications": 0,
        "history": list(history),
    }


async def test_low_confidence_with_order_number_goes_to_a_specialist():
    msg = "why was my order ORD-10002 cancelled?? I never asked for that, put it back"
    assert await hard_route_node(_state(msg, "order_modify"), {}) == {}
    # no specialist owns "complaint": treated as an order question
    assert await hard_route_node(_state(msg, "complaint"), {}) == {"intent": "order_status"}


async def test_low_confidence_without_order_number_still_asks():
    out = await hard_route_node(_state("why was my order cancelled??", "order_modify"), {})
    assert out == {"tool_group": "clarify"}


async def test_order_number_from_earlier_turn_counts():
    history = [{"role": "customer", "body": "it's ORD-10002"}]
    out = await hard_route_node(
        _state("why was it cancelled??", "order_modify", history=history), {}
    )
    assert out == {}


# --- seed -------------------------------------------------------------------


def test_seed_has_eligible_and_ineligible_change_orders_with_variants():
    orders = {o.key: o for o in build_orders()}
    variants = {v["sku"]: v for v in build_variants()}
    for key in (
        "ord_swap_ok",
        "ord_swap_shipped",
        "ord_swap_done",
        "ord_exchange_ok",
        "ord_exchange_closed",
        "ord_exchange_final_sale",
    ):
        for item in orders[key].items:
            assert item["sku"] in variants, (key, item["sku"])
    assert orders["ord_swap_ok"].modifiable_until and orders["ord_swap_ok"].status == "confirmed"
    assert orders["ord_swap_shipped"].modifiable_until is None
    assert orders["ord_swap_done"].items_modified_at is not None
    assert (
        orders["ord_exchange_closed"].return_window_ends
        < orders["ord_exchange_ok"].return_window_ends
    )
    assert orders["ord_exchange_final_sale"].items[0]["returnable"] is False
    assert any(not v["available"] for v in variants.values())
