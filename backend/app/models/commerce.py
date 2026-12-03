from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import ForeignKey, Numeric, Text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.sql import func

from app.db.session import Base


class Order(Base):
    __tablename__ = "orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_number: Mapped[str] = mapped_column(unique=True)  # 'ORD-10432'
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    # placed|confirmed|packed|shipped|in_transit|out_for_delivery|delivered|cancelled|returned
    # |exchange_requested
    status: Mapped[str]
    total_amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(default="INR")
    placed_at: Mapped[datetime]
    promised_delivery: Mapped[date | None]
    delivered_at: Mapped[datetime | None]
    cancellable_until: Mapped[datetime | None]  # policy input, NOT an LLM judgement
    return_window_ends: Mapped[date | None]  # policy input, NOT an LLM judgement
    shipping_address: Mapped[dict] = mapped_column(JSONB)
    # Policy inputs for order changes (items, shipping address), NOT an LLM
    # judgement: changes are allowed while the order has not shipped and now
    # is before modifiable_until. Items can be changed once per order -
    # items_modified_at is set by that change and blocks a second one.
    modifiable_until: Mapped[datetime | None]
    items_modified_at: Mapped[datetime | None]

    items: Mapped[list["OrderItem"]] = relationship(back_populates="order")
    shipments: Mapped[list["Shipment"]] = relationship(back_populates="order")
    transactions: Mapped[list["Transaction"]] = relationship(back_populates="order")


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    sku: Mapped[str]
    name: Mapped[str]
    qty: Mapped[int]
    unit_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    returnable: Mapped[bool] = mapped_column(default=True)

    order: Mapped[Order] = relationship(back_populates="items")


class ProductVariant(Base):
    """One buyable variant (size/colour/...) of a product. Variants of the
    same product share product_code; order_items.sku points at a variant sku.
    Swap and exchange targets come from here - never from the model.
    """

    __tablename__ = "product_variants"

    id: Mapped[int] = mapped_column(primary_key=True)
    sku: Mapped[str] = mapped_column(unique=True)
    product_code: Mapped[str] = mapped_column(index=True)
    product_name: Mapped[str]
    options: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"size": "M", "color": "blue"}
    price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    available: Mapped[bool] = mapped_column(default=True)

    @property
    def display_name(self) -> str:
        opts = ", ".join(f"{k}: {v}" for k, v in self.options.items())
        return f"{self.product_name} ({opts})" if opts else self.product_name


class PaymentMethod(Base):
    """A payment method on file for a customer. Used to pay or receive the
    price difference of an item change. `balance` is only set for gift cards.
    """

    __tablename__ = "payment_methods"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(
        ForeignKey("customers.id", ondelete="CASCADE"), index=True
    )
    ref: Mapped[str] = mapped_column(unique=True)  # 'PM-1-CARD'
    kind: Mapped[str]  # card | paypal | gift_card | upi
    label: Mapped[str | None]
    balance: Mapped[Decimal | None] = mapped_column(Numeric(12, 2))


class OrderItemChange(Base):
    """One line of a swap (pending order) or exchange (delivered order).
    Pending-order swaps also update order_items in place; exchanges leave
    order_items as delivered and only record what was asked for.
    """

    __tablename__ = "order_item_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    kind: Mapped[str]  # modify | exchange
    old_sku: Mapped[str]
    new_sku: Mapped[str]
    old_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    new_price: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    payment_method_ref: Mapped[str | None]  # who pays / gets the difference
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Shipment(Base):
    __tablename__ = "shipments"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"))
    carrier: Mapped[str]
    tracking_no: Mapped[str]
    status: Mapped[str]
    last_scan_at: Mapped[datetime | None]
    last_location: Mapped[str | None]
    eta: Mapped[date | None]
    events: Mapped[list] = mapped_column(JSONB, default=list)  # scan history

    order: Mapped[Order] = relationship(back_populates="shipments")


class Transaction(Base):
    __tablename__ = "transactions"

    id: Mapped[int] = mapped_column(primary_key=True)
    txn_ref: Mapped[str] = mapped_column(unique=True)  # 'TXN-88213'
    order_id: Mapped[int | None] = mapped_column(ForeignKey("orders.id"))
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"))
    type: Mapped[str]  # payment | refund | chargeback | adjustment
    method: Mapped[str]  # card | upi | netbanking | wallet | cod
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    currency: Mapped[str] = mapped_column(default="INR")
    status: Mapped[str]  # pending|authorized|captured|failed|refund_initiated|refunded|reversed
    gateway_ref: Mapped[str | None]
    failure_code: Mapped[str | None]
    created_at: Mapped[datetime]
    settled_at: Mapped[datetime | None]

    order: Mapped[Order | None] = relationship(back_populates="transactions")
    refunds: Mapped[list["Refund"]] = relationship(back_populates="transaction")


class Refund(Base):
    """Separate from transactions: a refund has an approval lifecycle a payment
    does not, and that lifecycle - AI requests, policy denies, human approves,
    processed - is the most demo-critical write path in the system.
    """

    __tablename__ = "refunds"

    id: Mapped[int] = mapped_column(primary_key=True)
    transaction_id: Mapped[int] = mapped_column(ForeignKey("transactions.id"))
    ticket_id: Mapped[int | None] = mapped_column(ForeignKey("tickets.id"))
    amount: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    reason: Mapped[str] = mapped_column(Text)
    # requested (waiting in the approval queue) | approved | rejected | processing | completed
    status: Mapped[str] = mapped_column(index=True)
    requested_by_type: Mapped[str]  # ai | human
    requested_by_id: Mapped[str | None]
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("human_agents.id"))
    expected_credit_by: Mapped[date | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    transaction: Mapped[Transaction] = relationship(back_populates="refunds")


__all__ = [
    "Order", "OrderItem", "ProductVariant", "PaymentMethod", "OrderItemChange",
    "Shipment", "Transaction", "Refund",
]
