"""Gives every eval case the same starting data.

Many cases share a customer and an order: five use ORD-10007, and the first
one cancels it. Without a reset, the other four would be scored against an
order that is already gone. So the harness copies each customer's business rows
once, before the first case, and puts them back before every case.

Only orders, payments and the customer's own row are reset. Tickets, messages
and run history stay, so a run can still be inspected afterwards. Anything else
that changes these customers' orders during a run is undone too, so don't use
the app on the same database while an eval is running.
"""

import asyncio
from collections import defaultdict

from sqlalchemy import delete, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Customer,
    Order,
    OrderItem,
    OrderItemChange,
    PaymentMethod,
    Refund,
    Shipment,
    Transaction,
)


def _owned_rows(customer_id: int) -> list[tuple]:
    """(table, filter) pairs, parents first so rows can be inserted in this order."""
    orders = select(Order.id).where(Order.customer_id == customer_id)
    payments = select(Transaction.id).where(Transaction.customer_id == customer_id)
    return [
        (Order.__table__, Order.customer_id == customer_id),
        (OrderItem.__table__, OrderItem.order_id.in_(orders)),
        (Shipment.__table__, Shipment.order_id.in_(orders)),
        (OrderItemChange.__table__, OrderItemChange.order_id.in_(orders)),
        (Transaction.__table__, Transaction.customer_id == customer_id),
        (Refund.__table__, Refund.transaction_id.in_(payments)),
        (PaymentMethod.__table__, PaymentMethod.customer_id == customer_id),
    ]


class CaseData:
    def __init__(self) -> None:
        self._rows: dict[int, list[list[dict]]] = {}
        self._customers: dict[int, dict] = {}
        # Cases for one customer take turns; a reset must not pull the data
        # out from under a case that is still running.
        self.turn: dict[int | None, asyncio.Lock] = defaultdict(asyncio.Lock)

    async def save(self, session: AsyncSession, customer_ids: set[int]) -> None:
        for customer_id in customer_ids:
            self._rows[customer_id] = [
                [dict(r) for r in (await session.execute(select(t).where(f))).mappings()]
                for t, f in _owned_rows(customer_id)
            ]
            customer = Customer.__table__
            row = (
                await session.execute(select(customer).where(customer.c.id == customer_id))
            ).mappings().one()
            self._customers[customer_id] = dict(row)

    async def restore(self, session: AsyncSession, customer_id: int) -> None:
        """Puts one customer's rows back. The caller commits."""
        tables = _owned_rows(customer_id)
        for table, owned in reversed(tables):
            await session.execute(delete(table).where(owned))
        for (table, _), rows in zip(tables, self._rows[customer_id], strict=True):
            if rows:
                await session.execute(insert(table), rows)
        customer = Customer.__table__
        await session.execute(
            update(customer)
            .where(customer.c.id == customer_id)
            .values(**self._customers[customer_id])
        )

    @property
    def customer_ids(self) -> list[int]:
        return list(self._rows)
