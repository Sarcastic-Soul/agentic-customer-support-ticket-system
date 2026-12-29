"""Item swaps, exchanges and address changes. What is allowed comes from data
(status, deadlines, sizes in stock, flags), never from the model."""

from datetime import timedelta
from decimal import Decimal

from shop import NOW, SHIRT, add_variants, call, make_customer, make_order
from sqlalchemy import select

from app.models import OrderItem, OrderItemChange, PaymentMethod, Transaction
from app.seed.data import build_orders, build_variants

LARGE, SMALL, EXTRA_SMALL = "TST-SHIRT-L", "TST-SHIRT-S", "TST-SHIRT-XS"
NEW_ADDRESS = {"line1": "9 New Rd", "city": "Delhi", "postal_code": "110001", "country": "IN"}


async def _change(session, tool, order, new_sku, *, sku=SHIRT, context=None, **extra):
    args = {
        "order_number": order.order_number, "changes": [{"sku": sku, "new_sku": new_sku}], **extra,
    }
    return await call(session, order.customer_id, tool, args, **(context or {}))


async def _swap(session, order, new_sku, **kwargs):
    return await _change(session, "modify_order_items", order, new_sku, **kwargs)


async def _exchange(session, order, new_sku):
    return await _change(session, "exchange_order_items", order, new_sku)


async def _rows(session, model, order):
    return (
        await session.execute(select(model).where(model.order_id == order.id).order_by(model.id))
    ).scalars().all()


async def test_a_swap_settles_the_price_difference(session):
    await add_variants(session)
    order = await make_order(session)
    planned = await _swap(session, order, LARGE, context={"propose_only": True})
    assert planned["proposed"]
    await session.refresh(order)
    assert order.items_modified_at is None and order.total_amount == Decimal("50.00")

    result = await _swap(session, order, LARGE)
    assert result["modified"] and result["price_difference"] == "10.00"
    await session.refresh(order)
    assert order.items_modified_at and order.total_amount == Decimal("60.00")
    [item] = await _rows(session, OrderItem, order)
    assert (item.sku, item.unit_price) == (LARGE, Decimal("60.00"))
    [change] = await _rows(session, OrderItemChange, order)
    assert (change.kind, change.old_sku, change.new_sku) == ("modify", SHIRT, LARGE)
    charge = (await _rows(session, Transaction, order))[-1]
    assert charge.txn_ref == result["transaction_ref"]
    assert (charge.type, charge.amount, charge.status) == ("payment", Decimal("10"), "captured")

    cheaper = await make_order(session)
    assert (await _swap(session, cheaper, EXTRA_SMALL))["price_difference"] == "-10.00"
    refund = (await _rows(session, Transaction, cheaper))[-1]
    assert (refund.type, refund.amount, refund.status) == (
        "refund", Decimal("10"), "refund_initiated",
    )


async def test_swaps_that_are_refused(session):
    await add_variants(session)
    order = await make_order(session)
    shipped = await make_order(session, status="shipped")
    late = await make_order(session, modifiable_until=None)
    for target, new_sku, extra, reason in [
        (order, "TST-SHIRT-XXL", {}, "not available"),
        (order, "TST-SHOE-1", {}, "same product"),
        (order, "NOPE", {}, "does not exist"),
        (order, LARGE, {"payment_method_ref": "PM-X"}, "not on file"),
        (shipped, LARGE, {}, "shipped"),
        (late, LARGE, {}, "window"),
    ]:
        result = await _swap(session, target, new_sku, **extra)
        assert result["denied"] and reason in result["reason"], (new_sku, result)
    missing = await _swap(session, order, LARGE, sku="NOPE")
    assert missing["error"] == "item_not_found_on_order"

    # an order can be changed once
    assert (await _swap(session, order, LARGE))["modified"]
    assert "already changed once" in (await _swap(session, order, SMALL, sku=LARGE))["reason"]


async def test_a_gift_card_must_cover_the_difference(session):
    await add_variants(session)
    order = await make_order(session)
    cards = {
        ref: PaymentMethod(
            customer_id=order.customer_id, ref=ref, kind="gift_card", label="gift",
            balance=Decimal(balance),
        )
        for ref, balance in {"TST-GIFT-LOW": "5.00", "TST-GIFT-OK": "25.00"}.items()
    }
    session.add_all(cards.values())
    await session.flush()
    low = await _swap(session, order, LARGE, payment_method_ref="TST-GIFT-LOW")
    assert low["denied"] and "balance" in low["reason"]
    assert (await _swap(session, order, LARGE, payment_method_ref="TST-GIFT-OK"))["modified"]
    await session.refresh(cards["TST-GIFT-OK"])
    assert cards["TST-GIFT-OK"].balance == Decimal("15.00")


async def test_exchanges(session):
    await add_variants(session)

    async def delivered(days_left=3, **kwargs):
        return await make_order(
            session, status="delivered", modifiable_until=None,
            return_window_ends=(NOW + timedelta(days=days_left)).date(), **kwargs,
        )

    order = await delivered()
    result = await _exchange(session, order, LARGE)
    assert result["exchange_requested"] and result["price_difference"] == "10.00"
    await session.refresh(order)
    assert order.status == "exchange_requested"
    # money is settled when the item comes back, so no new payment yet
    assert len(await _rows(session, Transaction, order)) == 1

    for target, reason in [
        (order, "delivered"),  # a second time
        (await delivered(days_left=-3), "return window"),
        (await delivered(returnable=False), "non-returnable"),
        (await make_order(session), "delivered"),
    ]:
        refused = await _exchange(session, target, LARGE)
        assert refused["denied"] and reason in refused["reason"], reason


async def test_changing_an_address(session):
    async def move(order, **extra):
        args = {"order_number": order.order_number, **NEW_ADDRESS, **extra}
        return await call(session, order.customer_id, "change_order_address", args)

    order = await make_order(session)
    refused = await move(order, city=" ")
    assert refused["denied"] and "city" in refused["reason"]
    assert (await move(order))["changed"]
    await session.refresh(order)
    assert order.shipping_address["city"] == "Delhi"
    refused = await move(await make_order(session, status="shipped"))
    assert refused["denied"] and "shipped" in refused["reason"]

    # the profile address needs a verified account
    known, unknown = await make_customer(session), await make_customer(session, verified=False)
    assert (await call(session, known.id, "change_default_address", NEW_ADDRESS))["changed"]
    refused = await call(session, unknown.id, "change_default_address", NEW_ADDRESS)
    assert refused["denied"] and "not verified" in refused["reason"]
    no_code = NEW_ADDRESS | {"postal_code": ""}
    assert (await call(session, known.id, "change_default_address", no_code))["denied"]
    for customer in (known, unknown):
        await session.refresh(customer)
    assert known.default_address["city"] == "Delhi" and unknown.default_address is None


async def test_the_options_shown_are_the_ones_that_work(session):
    await add_variants(session)
    order = await make_order(session)
    result = await call(
        session, order.customer_id, "get_change_options", {"order_number": order.order_number}
    )
    assert result["can_change_items"] and result["can_change_address"]
    assert result["original_payment_method"].startswith("PM-SHOP-")
    [item] = result["items"]
    options = {o["sku"]: o for o in item["options"]}
    assert set(options) == {SMALL, LARGE, EXTRA_SMALL, "TST-SHIRT-XXL"}
    assert options["TST-SHIRT-XXL"]["available"] is False
    assert options[LARGE]["price_difference"] == "10.00"
    assert item["can_exchange"] is False  # not delivered


def test_the_sample_data_has_an_order_for_each_situation():
    orders = {o.key: o for o in build_orders()}
    variants = {v["sku"]: v for v in build_variants()}
    ok, closed = orders["ord_exchange_ok"], orders["ord_exchange_closed"]
    for key in ("ord_swap_ok", "ord_swap_shipped", "ord_swap_done", "ord_exchange_ok",
                "ord_exchange_closed", "ord_exchange_final_sale"):
        assert all(item["sku"] in variants for item in orders[key].items), key
    assert orders["ord_swap_ok"].modifiable_until and orders["ord_swap_ok"].status == "confirmed"
    assert orders["ord_swap_shipped"].modifiable_until is None
    assert orders["ord_swap_done"].items_modified_at is not None
    assert closed.return_window_ends < ok.return_window_ends
    assert orders["ord_exchange_final_sale"].items[0]["returnable"] is False
    assert any(not v["available"] for v in variants.values())
