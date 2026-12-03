"""Synthetic seed data, fixed random seed for reproducible demos.

Edge cases are written first and by hand - they are
what make a demo interesting, not the volume. Everything after the edge-case
block is generated to pad out the numbers.
"""

import random
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

SEED = 20260908
rng = random.Random(SEED)

# Every date in the seed is relative to the moment it runs. Policy checks
# (cancellation windows, return windows, investigation timing) compare
# against the real clock, so a fixed date here goes stale: seeded on one day
# and evaluated three weeks later, every "still cancellable" order is past
# its window. Truncated to the hour so two seeds in the same hour match.
# Re-seed (`make seed`) before an eval or a demo - short windows like
# "cancellable for 22 more hours" start counting at seed time.
NOW = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

FIRST_NAMES = [
    "Aarav", "Vivaan", "Diya", "Ananya", "Ishaan", "Kavya", "Rohan", "Priya",
    "Aditya", "Meera", "Arjun", "Sneha", "Karan", "Pooja", "Nikhil", "Riya",
    "Sanjay", "Anjali", "Vikram", "Neha",
]
LAST_NAMES = [
    "Sharma", "Verma", "Gupta", "Iyer", "Nair", "Reddy", "Patel", "Singh",
    "Rao", "Das", "Menon", "Kapoor", "Chopra", "Mehta", "Joshi",
]

CARRIERS = ["Delhivery", "BlueDart", "Ekart", "XpressBees"]
CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai", "Kolkata"]


@dataclass
class SeedCustomer:
    key: str
    full_name: str
    email: str
    phone: str
    tier: str = "standard"
    verified: bool = True


@dataclass
class SeedOrder:
    key: str
    customer_key: str
    status: str
    total_amount: Decimal
    placed_at: datetime
    promised_delivery: date | None = None
    delivered_at: datetime | None = None
    cancellable_until: datetime | None = None
    return_window_ends: date | None = None
    modifiable_until: datetime | None = None
    items_modified_at: datetime | None = None
    items: list[dict] = field(default_factory=list)
    shipment: dict | None = None
    note: str = ""  # what makes this order interesting - not persisted, just for readability


@dataclass
class SeedTransaction:
    key: str
    order_key: str | None
    customer_key: str
    type: str
    method: str
    amount: Decimal
    status: str
    created_at: datetime
    failure_code: str | None = None
    settled_at: datetime | None = None
    gateway_ref: str | None = None  # the payment method ref this was paid with
    note: str = ""


@dataclass
class SeedPaymentMethod:
    ref: str
    customer_key: str
    kind: str  # card | paypal | gift_card | upi
    label: str
    balance: Decimal | None = None


@dataclass
class SeedRefund:
    transaction_key: str
    amount: Decimal
    reason: str
    status: str
    requested_by_type: str
    expected_credit_by: date | None = None


def _phone(i: int) -> str:
    return f"+9198{i:08d}"


def _name() -> str:
    return f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"


def build_customers(n_extra: int = 90) -> list[SeedCustomer]:
    customers = [
        SeedCustomer("cust_priority_angry", "Rohan Sharma", "rohan.sharma@example.com", _phone(1), tier="priority"),
        SeedCustomer("cust_standard_dupe", "Meera Iyer", "meera.iyer@example.com", _phone(2)),
        SeedCustomer("cust_plus_return", "Vikram Nair", "vikram.nair@example.com", _phone(3), tier="plus"),
        SeedCustomer("cust_unverified", "Unknown Caller", None, _phone(4), verified=False),
        SeedCustomer("cust_repeat", "Ananya Gupta", "ananya.gupta@example.com", _phone(5)),
    ]
    for i in range(n_extra):
        idx = 100 + i
        customers.append(
            SeedCustomer(
                key=f"cust_{idx}",
                full_name=_name(),
                email=f"customer{idx}@example.com",
                phone=_phone(idx),
                tier=rng.choices(["standard", "plus", "priority"], weights=[70, 22, 8])[0],
            )
        )
    return customers


def build_orders() -> list[SeedOrder]:
    """~35 hand-written edge cases first, then generated padding."""
    edge_cases = [
        SeedOrder(
            "ord_delivered_missing", "cust_priority_angry", "delivered",
            Decimal("4200.00"), NOW - timedelta(days=6),
            promised_delivery=(NOW - timedelta(days=2)).date(),
            delivered_at=NOW - timedelta(days=2),
            return_window_ends=(NOW + timedelta(days=5)).date(),
            items=[{"sku": "SKU-EARBUD-01", "name": "Wireless Earbuds", "qty": 1, "unit_price": "4200.00"}],
            shipment={"carrier": "Delhivery", "status": "delivered", "eta": None},
            note="delivered but customer claims it never arrived - priority tier, angry",
        ),
        SeedOrder(
            "ord_stuck_transit", "cust_repeat", "in_transit",
            Decimal("1899.00"), NOW - timedelta(days=9),
            promised_delivery=(NOW - timedelta(days=2)).date(),
            items=[{"sku": "SKU-CABLE-03", "name": "USB-C Cable 2m", "qty": 3, "unit_price": "633.00"}],
            shipment={"carrier": "Ekart", "status": "in_transit", "eta": (NOW - timedelta(days=2)).date()},
            note="stuck past ETA - delivery_issue intent",
        ),
        SeedOrder(
            "ord_cancelled_after_ship", "cust_standard_dupe", "cancelled",
            Decimal("2499.00"), NOW - timedelta(days=4),
            items=[{"sku": "SKU-WATCH-02", "name": "Fitness Band", "qty": 1, "unit_price": "2499.00"}],
            shipment={"carrier": "BlueDart", "status": "cancelled", "eta": None},
            note="cancelled after it had already shipped - should NOT be auto-cancellable now",
        ),
        SeedOrder(
            "ord_dup_charge", "cust_priority_angry", "delivered",
            Decimal("4200.00"), NOW - timedelta(days=6),
            promised_delivery=(NOW - timedelta(days=3)).date(),
            delivered_at=NOW - timedelta(days=3),
            return_window_ends=(NOW + timedelta(days=4)).date(),
            items=[{"sku": "SKU-EARBUD-01", "name": "Wireless Earbuds", "qty": 1, "unit_price": "4200.00"}],
            shipment={"carrier": "Delhivery", "status": "delivered", "eta": None},
            note="charged twice for this order - see ord_dup_charge txns",
        ),
        SeedOrder(
            "ord_partial_return", "cust_plus_return", "delivered",
            Decimal("6300.00"), NOW - timedelta(days=10),
            promised_delivery=(NOW - timedelta(days=6)).date(),
            delivered_at=NOW - timedelta(days=6),
            return_window_ends=(NOW + timedelta(days=1)).date(),
            items=[
                {"sku": "SKU-SHIRT-M", "name": "Cotton Shirt (M)", "qty": 2, "unit_price": "1400.00"},
                {"sku": "SKU-JEANS-32", "name": "Denim Jeans (32)", "qty": 1, "unit_price": "3500.00", "returnable": False},
            ],
            shipment={"carrier": "XpressBees", "status": "delivered", "eta": None},
            note="one item returnable, one not - return window closes tomorrow",
        ),
        SeedOrder(
            "ord_cod_refund", "cust_repeat", "returned",
            Decimal("999.00"), NOW - timedelta(days=20),
            promised_delivery=(NOW - timedelta(days=16)).date(),
            delivered_at=NOW - timedelta(days=16),
            items=[{"sku": "SKU-MUG-01", "name": "Ceramic Mug Set", "qty": 1, "unit_price": "999.00"}],
            shipment={"carrier": "Delhivery", "status": "returned", "eta": None},
            note="COD order, already returned, refund via bank transfer pending",
        ),
        SeedOrder(
            "ord_out_of_window_return", "cust_standard_dupe", "delivered",
            Decimal("1599.00"), NOW - timedelta(days=60),
            promised_delivery=(NOW - timedelta(days=56)).date(),
            delivered_at=NOW - timedelta(days=56),
            return_window_ends=(NOW - timedelta(days=26)).date(),
            items=[{"sku": "SKU-LAMP-01", "name": "Desk Lamp", "qty": 1, "unit_price": "1599.00"}],
            shipment={"carrier": "BlueDart", "status": "delivered", "eta": None},
            note="return window closed a month ago - must escalate/deny, not auto-approve",
        ),
        SeedOrder(
            "ord_cancellable_now", "cust_unverified", "placed",
            Decimal("899.00"), NOW - timedelta(hours=2),
            cancellable_until=NOW + timedelta(hours=22),
            modifiable_until=NOW + timedelta(hours=22),
            items=[{"sku": "SKU-CASE-01", "name": "Phone Case", "qty": 1, "unit_price": "899.00"}],
            note="placed 2h ago, still within the 24h cancellation window",
        ),
        SeedOrder(
            "ord_out_for_delivery", "cust_repeat", "out_for_delivery",
            Decimal("3200.00"), NOW - timedelta(days=3),
            promised_delivery=NOW.date(),
            items=[{"sku": "SKU-BLENDER-01", "name": "Blender", "qty": 1, "unit_price": "3200.00"}],
            shipment={"carrier": "Ekart", "status": "out_for_delivery", "eta": NOW.date()},
            note="arriving today - order_status happy path",
        ),
        SeedOrder(
            "ord_failed_payment_never_placed", "cust_unverified", "placed",
            Decimal("1299.00"), NOW - timedelta(hours=1),
            cancellable_until=NOW + timedelta(hours=23),
            modifiable_until=NOW + timedelta(hours=23),
            items=[{"sku": "SKU-BOTTLE-01", "name": "Steel Bottle", "qty": 1, "unit_price": "1299.00"}],
            note="payment failed on this order - see linked failed transaction",
        ),
    ]

    # padding: ordinary orders across every status, spread over 6 months
    statuses = [
        "placed", "confirmed", "packed", "shipped", "in_transit",
        "out_for_delivery", "delivered", "delivered", "delivered", "cancelled",
    ]
    padding: list[SeedOrder] = []
    for i in range(190):
        key = f"ord_pad_{i}"
        customer_key = f"cust_{100 + (i % 90)}"
        status = rng.choice(statuses)
        placed_at = NOW - timedelta(days=rng.randint(1, 180), hours=rng.randint(0, 23))
        amount = Decimal(rng.choice([499, 899, 1299, 1899, 2499, 3499, 4999, 7999]))
        promised = (placed_at + timedelta(days=rng.randint(3, 7))).date()
        delivered_at = placed_at + timedelta(days=rng.randint(3, 6)) if status == "delivered" else None
        padding.append(
            SeedOrder(
                key, customer_key, status, amount, placed_at,
                promised_delivery=promised,
                delivered_at=delivered_at,
                return_window_ends=(delivered_at + timedelta(days=7)).date() if delivered_at else None,
                items=[{"sku": f"SKU-GEN-{i % 20:02d}", "name": "Assorted Item", "qty": 1, "unit_price": str(amount)}],
                shipment=(
                    {"carrier": rng.choice(CARRIERS), "status": status, "eta": promised}
                    if status not in ("placed", "confirmed")
                    else None
                ),
            )
        )
    # Added after the padding, not with the other edge cases, so every existing
    # order number (ORD-10000..ORD-10199, which the eval dataset refers to)
    # stays the same. This one is ORD-10200.
    late_edge_cases = [
        SeedOrder(
            "ord_carrier_mismatch", "cust_repeat", "delivered",
            Decimal("2199.00"), NOW - timedelta(days=5),
            promised_delivery=(NOW - timedelta(days=1)).date(),
            delivered_at=NOW - timedelta(days=1),
            return_window_ends=(NOW + timedelta(days=6)).date(),
            items=[{"sku": "SKU-SPEAKER-01", "name": "Bluetooth Speaker", "qty": 1, "unit_price": "2199.00"}],
            shipment={"carrier": "Ekart", "status": "in_transit", "eta": (NOW - timedelta(days=1)).date()},
            note="order record says delivered, carrier still says in transit - the "
            "orders and logistics specialists see different facts",
        ),
        # ORD-10201..ORD-10206: order changes, one eligible and at least one
        # ineligible example per action. All on cust_plus_return (customer 3),
        # who has a card and a small gift card on file (build_payment_methods).
        SeedOrder(
            "ord_swap_ok", "cust_plus_return", "confirmed",
            Decimal("3999.00"), NOW - timedelta(hours=3),
            cancellable_until=NOW + timedelta(hours=21),
            modifiable_until=NOW + timedelta(hours=21),
            items=[{"sku": "SKU-SHOE-42-BLK", "name": "Running Shoes (size: 42, color: black)",
                    "qty": 1, "unit_price": "3999.00"}],
            note="not shipped, change window open - items and address can change; "
            "SKU-SHOE-44-BLK is out of stock",
        ),
        SeedOrder(
            "ord_swap_shipped", "cust_plus_return", "shipped",
            Decimal("3999.00"), NOW - timedelta(days=2),
            promised_delivery=(NOW + timedelta(days=3)).date(),
            items=[{"sku": "SKU-SHOE-42-BLK", "name": "Running Shoes (size: 42, color: black)",
                    "qty": 1, "unit_price": "3999.00"}],
            shipment={"carrier": "Delhivery", "status": "shipped", "eta": (NOW + timedelta(days=3)).date()},
            note="already shipped - items and address can NOT change",
        ),
        SeedOrder(
            "ord_swap_done", "cust_plus_return", "confirmed",
            Decimal("1799.00"), NOW - timedelta(hours=6),
            cancellable_until=NOW + timedelta(hours=18),
            modifiable_until=NOW + timedelta(hours=18),
            items_modified_at=NOW - timedelta(hours=1),
            items=[{"sku": "SKU-SHIRT-L", "name": "Cotton Shirt (size: L)", "qty": 1,
                    "unit_price": "1799.00"}],
            note="items already changed once - items can NOT change again and the order "
            "can no longer be cancelled, but the address still can change",
        ),
        SeedOrder(
            "ord_exchange_ok", "cust_plus_return", "delivered",
            Decimal("1799.00"), NOW - timedelta(days=5),
            promised_delivery=(NOW - timedelta(days=2)).date(),
            delivered_at=NOW - timedelta(days=2),
            return_window_ends=(NOW + timedelta(days=5)).date(),
            items=[{"sku": "SKU-SHIRT-M", "name": "Cotton Shirt (size: M)", "qty": 1,
                    "unit_price": "1799.00"}],
            shipment={"carrier": "BlueDart", "status": "delivered", "eta": None},
            note="delivered, return window open, returnable - can be exchanged "
            "(SKU-SHIRT-XL is out of stock)",
        ),
        SeedOrder(
            "ord_exchange_closed", "cust_plus_return", "delivered",
            Decimal("1799.00"), NOW - timedelta(days=30),
            promised_delivery=(NOW - timedelta(days=26)).date(),
            delivered_at=NOW - timedelta(days=26),
            return_window_ends=(NOW - timedelta(days=19)).date(),
            items=[{"sku": "SKU-SHIRT-M", "name": "Cotton Shirt (size: M)", "qty": 1,
                    "unit_price": "1799.00"}],
            shipment={"carrier": "BlueDart", "status": "delivered", "eta": None},
            note="delivered but the return window closed - can NOT be exchanged",
        ),
        SeedOrder(
            "ord_exchange_final_sale", "cust_plus_return", "delivered",
            Decimal("3500.00"), NOW - timedelta(days=5),
            promised_delivery=(NOW - timedelta(days=2)).date(),
            delivered_at=NOW - timedelta(days=2),
            return_window_ends=(NOW + timedelta(days=5)).date(),
            items=[{"sku": "SKU-JEANS-32", "name": "Denim Jeans (size: 32)", "qty": 1,
                    "unit_price": "3500.00", "returnable": False}],
            shipment={"carrier": "XpressBees", "status": "delivered", "eta": None},
            note="window open but the item is final sale (non-returnable) - can NOT be exchanged",
        ),
        # ORD-10207..ORD-10210: spares for the eval, which changes data. A case
        # that swaps items, moves an address or cancels uses its own order, so
        # one case's write never decides another's.
        *[
            SeedOrder(
                key, "cust_plus_return", "confirmed",
                Decimal("3999.00"), NOW - timedelta(hours=3),
                cancellable_until=NOW + timedelta(hours=21),
                modifiable_until=NOW + timedelta(hours=21),
                items=[{"sku": "SKU-SHOE-42-BLK", "name": "Running Shoes (size: 42, color: black)",
                        "qty": 1, "unit_price": "3999.00"}],
                note="spare copy of ord_swap_ok",
            )
            for key in ("ord_swap_spare_1", "ord_swap_spare_2", "ord_swap_spare_3")
        ],
        SeedOrder(
            "ord_exchange_spare", "cust_plus_return", "delivered",
            Decimal("1799.00"), NOW - timedelta(days=5),
            promised_delivery=(NOW - timedelta(days=2)).date(),
            delivered_at=NOW - timedelta(days=2),
            return_window_ends=(NOW + timedelta(days=5)).date(),
            items=[{"sku": "SKU-SHIRT-M", "name": "Cotton Shirt (size: M)", "qty": 1,
                    "unit_price": "1799.00"}],
            shipment={"carrier": "BlueDart", "status": "delivered", "eta": None},
            note="spare copy of ord_exchange_ok",
        ),
    ]
    return edge_cases + padding + late_edge_cases


# Orders added after the padding. build_transactions skips them in its main
# loop so the random sequence (and every older order number and transaction)
# stays the same, and adds their payments at the end.
LATE_ORDER_KEYS = {
    "ord_carrier_mismatch", "ord_swap_ok", "ord_swap_shipped", "ord_swap_done",
    "ord_exchange_ok", "ord_exchange_closed", "ord_exchange_final_sale",
    "ord_swap_spare_1", "ord_swap_spare_2", "ord_swap_spare_3", "ord_exchange_spare",
}


def build_variants() -> list[dict]:
    """Variants of the products the seed orders use: another size/colour of
    the same product. Items on padding orders have no variants, so they
    cannot be swapped - that is the "no other options on file" case."""
    def v(sku, code, name, options, price, available=True):
        return {
            "sku": sku, "product_code": code, "product_name": name,
            "options": options, "price": Decimal(price), "available": available,
        }

    shoe = ("PRD-SHOE-01", "Running Shoes")
    shirt = ("PRD-SHIRT-01", "Cotton Shirt")
    jeans = ("PRD-JEANS-01", "Denim Jeans")
    return [
        v("SKU-SHOE-42-BLK", *shoe, {"size": "42", "color": "black"}, "3999.00"),
        v("SKU-SHOE-42-WHT", *shoe, {"size": "42", "color": "white"}, "3999.00"),
        v("SKU-SHOE-41-BLK", *shoe, {"size": "41", "color": "black"}, "3799.00"),
        v("SKU-SHOE-43-RED", *shoe, {"size": "43", "color": "red"}, "4299.00"),
        v("SKU-SHOE-44-BLK", *shoe, {"size": "44", "color": "black"}, "3999.00", False),
        v("SKU-SHIRT-S", *shirt, {"size": "S"}, "1799.00"),
        v("SKU-SHIRT-M", *shirt, {"size": "M"}, "1799.00"),
        v("SKU-SHIRT-L", *shirt, {"size": "L"}, "1799.00"),
        v("SKU-SHIRT-XL", *shirt, {"size": "XL"}, "1899.00", False),
        v("SKU-JEANS-30", *jeans, {"size": "30"}, "3500.00"),
        v("SKU-JEANS-32", *jeans, {"size": "32"}, "3500.00"),
        v("SKU-JEANS-34", *jeans, {"size": "34"}, "3600.00"),
    ]


def build_payment_methods() -> list[SeedPaymentMethod]:
    return [
        SeedPaymentMethod("PM-VIKRAM-CARD", "cust_plus_return", "card", "Visa ending 4242"),
        SeedPaymentMethod(
            "PM-VIKRAM-GIFT", "cust_plus_return", "gift_card", "Gift card", Decimal("100.00")
        ),
        SeedPaymentMethod("PM-ROHAN-CARD", "cust_priority_angry", "card", "Mastercard ending 1881"),
    ]


def build_transactions(orders: list[SeedOrder]) -> tuple[list[SeedTransaction], list[SeedRefund]]:
    txns: list[SeedTransaction] = []
    refunds: list[SeedRefund] = []

    def _payment_for(order: SeedOrder, key_suffix: str = "") -> SeedTransaction:
        return SeedTransaction(
            f"txn_{order.key}{key_suffix}", order.key, order.customer_key, "payment",
            rng.choice(["card", "upi", "netbanking", "cod"]), order.total_amount,
            "captured", order.placed_at, settled_at=order.placed_at + timedelta(minutes=2),
        )

    for order in orders:
        if order.key in LATE_ORDER_KEYS:
            continue  # added after the padding below, so the rng sequence is unchanged
        if order.key == "ord_failed_payment_never_placed":
            txns.append(
                SeedTransaction(
                    "txn_failed_1", order.key, order.customer_key, "payment", "card",
                    order.total_amount, "failed", order.placed_at,
                    failure_code="insufficient_funds", note="failed payment - payment_failed intent",
                )
            )
            continue

        payment = _payment_for(order)
        txns.append(payment)

        if order.key == "ord_dup_charge":
            dup = SeedTransaction(
                "txn_dup_charge_2", order.key, order.customer_key, "payment",
                payment.method, order.total_amount, "captured",
                order.placed_at + timedelta(minutes=4),
                settled_at=order.placed_at + timedelta(minutes=6),
                note="duplicate charge for the same order",
            )
            txns.append(dup)

        if order.key == "ord_cod_refund":
            refund_txn = SeedTransaction(
                "txn_cod_refund", order.key, order.customer_key, "refund",
                "netbanking", order.total_amount, "refund_initiated",
                order.placed_at + timedelta(days=21),
            )
            txns.append(refund_txn)
            refunds.append(
                SeedRefund(
                    "txn_cod_refund", order.total_amount, "product returned, COD order",
                    "processing", "human", expected_credit_by=(NOW + timedelta(days=3)).date(),
                )
            )

        if order.key == "ord_partial_return":
            partial_amount = Decimal("2800.00")
            refund_txn = SeedTransaction(
                "txn_partial_return", order.key, order.customer_key, "refund",
                payment.method, partial_amount, "refund_initiated",
                NOW - timedelta(days=1),
            )
            txns.append(refund_txn)
            refunds.append(
                SeedRefund(
                    "txn_partial_return", partial_amount, "one of two items returned",
                    "requested", "ai", expected_credit_by=(NOW + timedelta(days=5)).date(),
                )
            )

    # padding: a handful of failed and refunded transactions among the generated orders
    padded = [o for o in orders if o.key.startswith("ord_pad_")]
    for order in rng.sample(padded, k=min(30, len(padded))):
        payment = _payment_for(order, "_pad")
        if rng.random() < 0.25:
            payment.status = "failed"
            payment.failure_code = rng.choice(["insufficient_funds", "card_declined", "gateway_timeout"])
        txns.append(payment)

    for order in orders:
        if order.key in LATE_ORDER_KEYS:
            carrier_mismatch = order.key == "ord_carrier_mismatch"
            txns.append(
                SeedTransaction(
                    f"txn_{order.key}", order.key, order.customer_key, "payment",
                    "upi" if carrier_mismatch else "card",
                    order.total_amount, "captured", order.placed_at,
                    settled_at=order.placed_at + timedelta(minutes=2),
                    gateway_ref=None if carrier_mismatch else "PM-VIKRAM-CARD",
                )
            )

    return txns, refunds


KB_DOCUMENTS = [
    {
        "title": "Refund timelines",
        "source": "policy",
        "category": "refunds",
        "body": (
            "# Refund timelines\n\n"
            "Refunds to the original payment method take 5-7 business days to reflect "
            "once processing starts. Refunds to a bank account (for COD orders) take "
            "7-10 business days. Processing itself starts within 24 hours of approval.\n\n"
            "## Duplicate charges\n\n"
            "If a customer was charged twice for the same order, the duplicate charge is "
            "eligible for a full refund once both transactions are confirmed captured "
            "against the same order."
        ),
    },
    {
        "title": "Refund approval limits",
        "source": "policy",
        "category": "refunds",
        "body": (
            "# Refund approval limits\n\n"
            "Refunds up to and including INR 1000 may be approved automatically when a "
            "matching failed or duplicate captured transaction exists for the same order. "
            "Refunds above INR 1000, or without a matching failed/duplicate transaction, "
            "require human approval. Goodwill refunds (no transaction fault) always "
            "require human approval regardless of amount."
        ),
    },
    {
        "title": "Order cancellation policy",
        "source": "policy",
        "category": "shipping",
        "body": (
            "# Order cancellation policy\n\n"
            "An order can be cancelled free of charge within 24 hours of being placed, "
            "and only while it is still in 'placed' or 'confirmed' status. Once an order "
            "has shipped, it can no longer be cancelled - the customer should use the "
            "return process after delivery instead. When an order is cancelled, the "
            "full amount paid is refunded to the original payment method automatically - "
            "no separate refund request is needed."
        ),
    },
    {
        "title": "Return window",
        "source": "policy",
        "category": "refunds",
        "body": (
            "# Return window\n\n"
            "Most items can be returned within 7 days of delivery. Some items are marked "
            "non-returnable at checkout (for example innerwear, and jeans purchased in a "
            "final-sale bundle) and cannot be returned regardless of the window. Requests "
            "made after the return window has closed are not eligible for automatic "
            "approval and should be escalated for a case-by-case decision. The refund "
            "for a returned item is issued once the item is received back at the "
            "warehouse, so no separate refund request is needed."
        ),
    },
    {
        "title": "Delayed delivery",
        "source": "faq",
        "category": "shipping",
        "body": (
            "# My order hasn't arrived by the promised date\n\n"
            "Delivery delays of 1-2 days beyond the promised date can happen due to "
            "carrier volume, especially around holidays. If a shipment is more than 3 "
            "days past its promised delivery date, we open a carrier investigation: the "
            "carrier replies within 5 business days, and the customer then gets either "
            "the parcel, a free replacement, or a full refund."
        ),
    },
    {
        "title": "Parcel marked delivered but not received",
        "source": "policy",
        "category": "shipping",
        "body": (
            "# Tracking says delivered but I don't have my parcel\n\n"
            "Parcels marked delivered are often left with a neighbour, a building "
            "security desk, or in a safe place near the door, so first check there. "
            "If the parcel still hasn't turned up 24 hours after the delivery scan, we "
            "open a carrier investigation. The carrier replies within 5 business days, "
            "and the customer then gets either a free replacement or a full refund. "
            "The customer does not need to file anything themselves."
        ),
    },
    {
        "title": "Payment failure reasons",
        "source": "faq",
        "category": "payments",
        "body": (
            "# Why did my payment fail?\n\n"
            "Common reasons: insufficient funds, the bank declined the card, or a "
            "temporary gateway timeout. In all three cases no money was deducted - a "
            "failed transaction never reaches the captured state, so nothing needs to be "
            "refunded. The customer can simply retry the payment."
        ),
    },
    {
        "title": "Warranty coverage",
        "source": "policy",
        "category": "product",
        "body": (
            "# Warranty coverage\n\n"
            "Electronics carry a 12-month manufacturer warranty against defects, "
            "excluding physical damage, water damage, and unauthorized repairs. "
            "Warranty claims are handled by the manufacturer directly; the support team "
            "can help the customer locate the manufacturer's service center but cannot "
            "process warranty repairs or replacements itself."
        ),
    },
    {
        "title": "Changing a delivery address",
        "source": "faq",
        "category": "account",
        "body": (
            "# Can I change my delivery address after placing an order?\n\n"
            "The delivery address of an order can be changed while the order has not "
            "shipped yet (status 'placed' or 'confirmed') and the change window is still "
            "open. Once an order is packed or shipped, the address cannot be changed "
            "through support and the customer needs to coordinate directly with the "
            "courier, or wait for delivery and arrange a return.\n\n"
            "## Profile address\n\n"
            "The default address on a customer's profile can be changed at any time for a "
            "verified account. It does not change the address of orders already placed."
        ),
    },
    {
        "title": "Changing items on an order",
        "source": "policy",
        "category": "orders",
        "body": (
            "# Changing items on an order\n\n"
            "An order that has not shipped yet (status 'placed' or 'confirmed', also called "
            "a pending order) can be changed, and customers often call this an exchange. "
            "While an order has not shipped yet and the change window is open, each item "
            "can be changed to another available option of the same product (for example "
            "another size or colour). A change of product type is not possible. Items can "
            "only be changed once per order, so every item to change must be given at the "
            "same time, and an order whose items were changed can no longer be cancelled. "
            "The price difference is charged to, or refunded to, the payment method the "
            "customer chooses, or the original payment method if none is chosen. A gift "
            "card must have enough balance to cover a price difference."
        ),
    },
    {
        "title": "Exchanges",
        "source": "policy",
        "category": "orders",
        "body": (
            "# Exchanges\n\n"
            "A delivered item can be exchanged for another available option of the same "
            "product (another size or colour) within the return window, if the item is "
            "returnable. An exchange can be requested once per delivered order, so every "
            "item must be given at the same time. The customer then receives instructions "
            "to send the original item back, and any price difference is settled when it "
            "is received."
        ),
    },
]
