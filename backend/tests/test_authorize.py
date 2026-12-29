"""authorize() decision tables. This is the one place a change is approved or
refused; the model never gets to override it. Pure functions, no database."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace

from app.config import settings
from app.policy.authorize import (
    Decision,
    authorize_cancel_order,
    authorize_carrier_investigation,
    authorize_refund,
    authorize_return_item,
)

ALLOW, DENY, HUMAN = Decision.ALLOW, Decision.DENY, Decision.REQUIRE_HUMAN
NOW = datetime.now(UTC)
HOUR, DAY = timedelta(hours=1), timedelta(days=1)


def _check(rows) -> None:
    """Each row: name, result, expected decision, words the reason must have."""
    wrong = [
        (name, result.decision, result.reason)
        for name, result, decision, words in rows
        if result.decision != decision or words not in (result.reason or "")
    ]
    assert not wrong


def test_cancelling():
    def cancel(status, until=NOW + HOUR):
        return authorize_cancel_order(SimpleNamespace(
            status=status, cancellable_until=until, items_modified_at=None,
        ))

    _check([
        ("in time", cancel("placed"), ALLOW, ""),
        ("too late", cancel("placed", NOW - HOUR), DENY, "window"),
        ("shipped", cancel("shipped"), DENY, "shipped"),
        ("twice", cancel("cancelled"), DENY, "already cancelled"),
    ])
    assert "shipped" not in cancel("cancelled").reason


def test_returning():
    def give_back(*, status="delivered", days_left=1, returnable=True):
        order = SimpleNamespace(
            status=status, return_window_ends=NOW.date() + days_left * DAY,
        )
        return authorize_return_item(order, SimpleNamespace(returnable=returnable))

    _check([
        ("in time", give_back(), ALLOW, ""),
        ("too late", give_back(days_left=-1), DENY, "window"),
        ("final sale", give_back(returnable=False), DENY, "non-returnable"),
        ("not delivered", give_back(status="exchange_requested"), DENY, "delivered"),
    ])


def test_refunding():
    ceiling = Decimal(str(settings.auto_refund_ceiling))
    _check([
        ("at the ceiling", authorize_refund(ceiling, True), ALLOW, ""),
        ("over it", authorize_refund(ceiling + Decimal("0.01"), True), HUMAN, "exceeds"),
        ("nothing went wrong", authorize_refund(Decimal("100"), False), HUMAN, "matching"),
    ])


def test_opening_a_carrier_investigation():
    def investigate(status, parcel, *, delivered=None, promised=None):
        order = SimpleNamespace(
            status=status, delivered_at=delivered,
            promised_delivery=promised.date() if promised else None,
        )
        return authorize_carrier_investigation(
            order, SimpleNamespace(status=parcel) if parcel else None
        )

    _check([
        ("just delivered", investigate("delivered", "delivered", delivered=NOW - 3 * HOUR),
         DENY, "neighbour"),
        ("delivered, never seen", investigate("delivered", "delivered", delivered=NOW - 2 * DAY),
         ALLOW, ""),
        ("a day late", investigate("shipped", "in_transit", promised=NOW - DAY), DENY, ""),
        ("stuck", investigate("shipped", "in_transit", promised=NOW - 6 * DAY), ALLOW, ""),
        ("not shipped", investigate("placed", None), DENY, ""),
    ])
