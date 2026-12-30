"""The order, delivery and payment tools against a real database: whose data
they show, what they change, and what they refuse. The full allow/deny tables
are in test_authorize.py."""

from datetime import timedelta

from shop import HOUR, NOW, SHIRT, add_variants, call, make_customer, make_order, payment_of
from sqlalchemy import func, select

from app.models import Order, OrderItem, Refund, Shipment, ToolCall, Transaction
from app.tools.registry import _REGISTRY

NO_REFERENCE = {"list_recent_orders", "change_default_address"}  # always the customer's own


async def test_no_tool_touches_another_customers_order(session):
    await add_variants(session)
    order = await make_order(session, parcel="in_transit")
    stranger = await make_customer(session)
    values = {
        "order_number": order.order_number, "txn_ref": payment_of(order), "sku": SHIRT,
        "reason": "x", "amount": "10.00", "changes": [{"sku": SHIRT, "new_sku": "TST-SHIRT-L"}],
        "line1": "x", "city": "y", "postal_code": "1", "country": "IN",
    }
    not_found = {"order_not_found", "transaction_not_found"}
    for name, spec in _REGISTRY.items():
        if name in NO_REFERENCE:
            continue
        args = {k: v for k, v in values.items() if k in spec.args_schema.model_fields}
        theirs = await call(session, stranger.id, name, args)
        assert theirs["error"] in not_found, name
        # the owner gets a real answer, so "not found" is about who is asking
        owners = await call(session, order.customer_id, name, args, propose_only=True)
        assert owners.get("error") not in not_found, name


async def test_reading_an_order_is_logged(session):
    order = await make_order(session, status="delivered")
    result = await call(
        session, order.customer_id, "get_order", {"order_number": order.order_number}
    )
    assert (result["status"], result["items"][0]["sku"]) == ("delivered", SHIRT)
    row = (
        await session.execute(select(ToolCall).order_by(ToolCall.id.desc()).limit(1))
    ).scalar_one()
    assert (row.tool_name, row.authorized) == ("get_order", True)
    assert row.result["order_number"] == order.order_number


async def test_the_order_list_says_when_older_ones_are_left_out(session, monkeypatch):
    customer = await make_customer(session)
    await make_order(session)  # someone else's
    mine = [
        await make_order(session, customer=customer, placed_at=NOW - timedelta(days=n))
        for n in range(4)
    ]
    everything = await call(session, customer.id, "list_recent_orders", {})
    assert len(everything["orders"]) == 4 and everything["older_orders_not_shown"] == 0

    monkeypatch.setattr("app.tools.orders.MAX_LISTED_ORDERS", 3)
    some = await call(session, customer.id, "list_recent_orders", {})
    assert [o["order_number"] for o in some["orders"]] == [o.order_number for o in mine[:3]]
    assert some["older_orders_not_shown"] == 1


async def test_cancelling_an_order(session):
    order = await make_order(session, cancellable_until=NOW + 2 * HOUR)
    args = {"order_number": order.order_number}
    asked = await call(session, order.customer_id, "check_cancellation_eligibility", args)
    assert asked["eligible"] and asked["cancellable_until"] == order.cancellable_until.isoformat()

    args["reason"] = "changed my mind"
    proposed = await call(
        session, order.customer_id, "request_cancellation", args, propose_only=True
    )
    assert proposed["proposed"] and order.status == "confirmed"  # nothing written yet
    done = await call(session, order.customer_id, "request_cancellation", args)
    assert done["cancelled"]
    await session.refresh(order)
    assert order.status == "cancelled"

    for state, reason in [
        ({"status": "shipped"}, "shipped"),
        ({"items_modified_at": NOW}, "already changed"),
    ]:
        order = await make_order(session, cancellable_until=NOW + 2 * HOUR, **state)
        args["order_number"] = order.order_number
        refused = await call(session, order.customer_id, "request_cancellation", args)
        assert refused["denied"] and reason in refused["reason"]
        await session.refresh(order)
        assert order.status != "cancelled"


async def test_a_final_sale_item_cannot_be_returned(session):
    order = await make_order(
        session, status="delivered", returnable=False,
        return_window_ends=(NOW + timedelta(days=3)).date(),
    )
    result = await call(session, order.customer_id, "initiate_return", {
        "order_number": order.order_number, "sku": SHIRT, "reason": "wrong size",
    })
    assert result["denied"] and "non-returnable" in result["reason"]


async def test_refunding(session):
    async def refund(order, amount, **context):
        # Models send amounts as text; that once crashed the ceiling check
        args = {"txn_ref": payment_of(order), "amount": amount, "reason": "x"}
        return await call(session, order.customer_id, "request_refund", args, **context)

    async def saved(result) -> Refund:
        return await session.get(Refund, result["refund_id"])

    # charged twice and under the ceiling: paid back at once, and only once
    double = await make_order(session, price="500.00", payments=2)
    status = await call(
        session, double.customer_id, "get_refund_status", {"txn_ref": payment_of(double)}
    )
    assert status == {"error": "no_refund_on_this_transaction"}
    refunds = select(func.count()).select_from(Refund)
    before = await session.scalar(refunds)
    planned = await refund(double, "500.00", propose_only=True)
    assert planned["proposed"] and not planned["needs_approval"]
    assert await session.scalar(refunds) == before  # a plan writes nothing
    paid = await refund(double, "500.00")
    assert paid["approved"] and paid["expected_credit_by"]
    again = await refund(double, "500.00")
    assert again["denied"] and again["refund_id"] == paid["refund_id"]

    # these wait for a person
    big = await make_order(session, price="5000.00", payments=2)
    result = await refund(big, "5000.00")
    assert result["pending_approval"] and "exceeds" in result["reason"]
    assert ((await saved(result)).status, (await saved(result)).expected_credit_by) == (
        "requested", None,
    )
    goodwill = await make_order(session, price="300.00")
    result = await refund(goodwill, "300.00")
    assert result["pending_approval"] and "matching" in result["reason"]
    # several refunds that pass the ceiling together (set by reconcile)
    one_of_many = await make_order(session, price="500.00", payments=2)
    assert (await refund(one_of_many, "500.00", force_approval=True))["pending_approval"]

    # never more than was paid
    assert (await refund(await make_order(session, price="300.00"), "900.00"))["denied"]


async def test_looking_for_a_lost_parcel(session):
    async def investigate(order, **context):
        args = {"order_number": order.order_number, "reason": "never came"}
        return await call(
            session, order.customer_id, "open_carrier_investigation", args, **context
        )

    lost = await make_order(
        session, status="delivered", parcel="delivered", delivered_at=NOW - 48 * HOUR
    )
    parcel = (
        await session.execute(select(Shipment).where(Shipment.order_id == lost.id))
    ).scalar_one()
    assert (await investigate(lost, propose_only=True))["proposed"] and parcel.events == []
    assert (await investigate(lost))["opened"]
    assert [e["type"] for e in parcel.events] == ["investigation_opened"]
    assert (await investigate(lost))["already_open"]

    early = await make_order(
        session, status="delivered", parcel="delivered", delivered_at=NOW - 3 * HOUR
    )
    assert (await investigate(early))["denied"]


async def test_an_invoice_has_the_real_figures_and_no_link(session):
    order = (
        await session.execute(select(Order).where(Order.order_number == "ORD-10000"))
    ).scalar_one()
    names = (
        await session.execute(select(OrderItem.name).where(OrderItem.order_id == order.id))
    ).scalars().all()
    invoice = await call(
        session, order.customer_id, "generate_invoice", {"order_number": "ORD-10000"}
    )
    assert invoice["total"] == str(order.total_amount) and invoice["transactions"]
    assert [i["name"] for i in invoice["items"]] == names
    assert "http" not in str(invoice)
    # Without this the reply guessed how the invoice arrives, and the fact-check
    # sent every "can you send me the invoice" to a person.
    assert "no PDF" in invoice["how_to_send"]


async def test_a_cancelled_order_says_it_cannot_be_reopened(session):
    for status, noted in [("cancelled", True), ("confirmed", False)]:
        order = await make_order(session, status=status)
        found = await call(
            session, order.customer_id, "get_order", {"order_number": order.order_number}
        )
        assert ("no way to reopen" in found.get("cancellation_note", "")) is noted


async def test_the_newest_refund_counts_after_a_rejected_one(session):
    order = await make_order(session)
    payment = (
        await session.execute(select(Transaction).where(Transaction.order_id == order.id))
    ).scalar_one()
    for status in ("rejected", "requested"):
        session.add(Refund(
            transaction_id=payment.id, amount=payment.amount, reason="late", status=status,
            requested_by_type="ai",
        ))
        await session.flush()
    found = await call(
        session, order.customer_id, "get_refund_status", {"txn_ref": payment.txn_ref}
    )
    assert found.get("status") == "requested"


async def test_two_lines_with_the_same_item_can_still_be_returned(session):
    order = await make_order(
        session, status="delivered", parcel="delivered", delivered_at=NOW,
        return_window_ends=(NOW + 48 * HOUR).date(),
    )
    session.add(OrderItem(
        order_id=order.id, sku=SHIRT, name="Test Shirt", qty=1, unit_price=order.total_amount,
        returnable=True,
    ))
    await session.flush()
    args = {"order_number": order.order_number, "sku": SHIRT}
    assert (await call(session, order.customer_id, "check_return_eligibility", args))["eligible"]
    done = await call(session, order.customer_id, "initiate_return", args | {"reason": "too big"})
    assert done.get("initiated")
