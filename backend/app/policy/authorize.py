"""Action authorization, enforced in code inside the tool wrapper - never in
a prompt. The model can request a refund; it cannot approve one above the
ceiling. See CLAUDE.md non-negotiable #3.

Thresholds come from Settings (app/config.py), not a separate constants
file - one source of truth for tunable numbers, matching how the rest of
the app reads config.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from typing import TYPE_CHECKING

from app.config import settings

if TYPE_CHECKING:
    from app.models import Customer, Order, OrderItem, PaymentMethod, ProductVariant, Shipment


class Decision(Enum):
    ALLOW = "allow"
    REQUIRE_HUMAN = "require_human"
    DENY = "deny"


@dataclass(frozen=True)
class AuthResult:
    decision: Decision
    reason: str


def authorize_cancel_order(order: "Order") -> AuthResult:
    if order.status == "cancelled":
        return AuthResult(Decision.DENY, "this order is already cancelled")
    if order.status not in ("placed", "confirmed"):
        return AuthResult(
            Decision.DENY,
            f"order status is {order.status!r} - already shipped or beyond, "
            "cancellation is no longer possible through support",
        )
    if order.items_modified_at is not None:
        return AuthResult(
            Decision.DENY,
            "the items on this order were already changed, and an order with changed "
            "items can no longer be cancelled through support",
        )
    now = datetime.now(UTC)
    if order.cancellable_until is None or now > order.cancellable_until:
        return AuthResult(Decision.DENY, "the 24-hour cancellation window has passed")
    return AuthResult(Decision.ALLOW, "within the cancellation window and not yet shipped")


def authorize_return_item(order: "Order", item: "OrderItem") -> AuthResult:
    if order.status != "delivered":
        return AuthResult(
            Decision.DENY,
            f"order status is {order.status!r} - only a delivered order can be returned",
        )
    if not item.returnable:
        return AuthResult(Decision.DENY, "this item is marked non-returnable")
    if order.return_window_ends is None or datetime.now(UTC).date() > order.return_window_ends:
        return AuthResult(Decision.DENY, "the return window for this order has closed")
    return AuthResult(Decision.ALLOW, "within the return window and the item is returnable")


def authorize_refund(amount: Decimal, has_matching_failed_or_duplicate_txn: bool) -> AuthResult:
    ceiling = Decimal(str(settings.auto_refund_ceiling))
    if amount > ceiling:
        return AuthResult(
            Decision.REQUIRE_HUMAN,
            f"refund amount {amount} exceeds the auto-approval ceiling of {ceiling}",
        )
    if not has_matching_failed_or_duplicate_txn:
        return AuthResult(
            Decision.REQUIRE_HUMAN,
            "no matching failed or duplicate transaction found for this order - "
            "goodwill refunds always require human approval",
        )
    return AuthResult(
        Decision.ALLOW,
        f"amount within the {ceiling} auto-approval ceiling and a matching "
        "failed/duplicate transaction exists",
    )


def authorize_carrier_investigation(order: "Order", shipment: "Shipment | None") -> AuthResult:
    """A lost-parcel investigation is the AI's way of handling "tracking says
    delivered but I never got it" or "stuck for days" without a human - but
    only once the waiting period in the knowledge base has passed. Timing is
    read from the order and shipment rows, never judged by the model.
    """
    if shipment is None:
        return AuthResult(Decision.DENY, "the order has not shipped yet")
    now = datetime.now(UTC)
    if shipment.status == "delivered" or order.status == "delivered":
        if order.delivered_at is None:
            return AuthResult(Decision.DENY, "no delivery time recorded for this order")
        wait = timedelta(hours=settings.investigation_wait_hours)
        if now - order.delivered_at < wait:
            return AuthResult(
                Decision.DENY,
                f"it has been under {settings.investigation_wait_hours} hours since the "
                "delivery scan - parcels are often with a neighbour or building security",
            )
        return AuthResult(Decision.ALLOW, "marked delivered over 24 hours ago and not received")
    if shipment.status in ("shipped", "in_transit", "out_for_delivery", "packed"):
        if order.promised_delivery is None:
            return AuthResult(Decision.DENY, "no promised delivery date to measure a delay against")
        late_by = (now.date() - order.promised_delivery).days
        if late_by <= settings.investigation_stuck_days:
            return AuthResult(
                Decision.DENY,
                f"only {max(late_by, 0)} day(s) past the promised date - delays up to "
                f"{settings.investigation_stuck_days} days are normal",
            )
        return AuthResult(Decision.ALLOW, f"{late_by} days past the promised delivery date")
    return AuthResult(
        Decision.DENY, f"shipment status is {shipment.status!r}, nothing to investigate"
    )


# --- order changes ---------------------------------------------------------
# Every function below reads eligibility from data (status, deadlines, flags,
# variant rows) and is called by the tool wrapper - never by a prompt.

_ADDRESS_REQUIRED = ("line1", "city", "postal_code", "country")


def authorize_modify_order(order: "Order") -> AuthResult:
    """Anything that changes a pending order (address, items): not shipped
    yet and still inside the change window."""
    if order.status not in ("placed", "confirmed"):
        return AuthResult(
            Decision.DENY,
            f"order status is {order.status!r} - the order has already shipped or is "
            "closed, so it can no longer be changed through support",
        )
    if order.modifiable_until is None or datetime.now(UTC) > order.modifiable_until:
        return AuthResult(Decision.DENY, "the window for changing this order has passed")
    return AuthResult(Decision.ALLOW, "not shipped yet and within the change window")


def authorize_modify_items(order: "Order") -> AuthResult:
    base = authorize_modify_order(order)
    if base.decision != Decision.ALLOW:
        return base
    if order.items_modified_at is not None:
        return AuthResult(
            Decision.DENY,
            "the items on this order were already changed once - items can only be "
            "changed once per order",
        )
    return AuthResult(Decision.ALLOW, "items have not been changed before")


def authorize_exchange_items(order: "Order", item: "OrderItem") -> AuthResult:
    """An exchange is a return of the item plus a new one: same delivered
    status, return window and returnable flag as authorize_return_item."""
    if order.status != "delivered":
        return AuthResult(
            Decision.DENY,
            f"order status is {order.status!r} - only a delivered order can be exchanged",
        )
    return authorize_return_item(order, item)


def authorize_variant_swap(
    current: "ProductVariant | None", new: "ProductVariant | None"
) -> AuthResult:
    if current is None:
        return AuthResult(Decision.DENY, "this item has no other options on file")
    if new is None:
        return AuthResult(Decision.DENY, "the requested option does not exist")
    if new.product_code != current.product_code:
        return AuthResult(
            Decision.DENY, "an item can only be changed to another option of the same product"
        )
    if new.sku == current.sku:
        return AuthResult(Decision.DENY, "the new option is the same as the current one")
    if not new.available:
        return AuthResult(Decision.DENY, "the requested option is not available")
    return AuthResult(Decision.ALLOW, "an available option of the same product")


def authorize_price_difference(
    difference: Decimal, method: "PaymentMethod | None"
) -> AuthResult:
    """difference > 0: the customer pays; < 0: the customer is refunded."""
    if difference > 0 and method is not None and method.balance is not None:
        if method.balance < difference:
            return AuthResult(
                Decision.DENY,
                f"the {method.kind.replace('_', ' ')} balance {method.balance} does not "
                f"cover the price difference of {difference}",
            )
    ceiling = Decimal(str(settings.auto_refund_ceiling))
    if difference < 0 and -difference > ceiling:
        return AuthResult(
            Decision.REQUIRE_HUMAN,
            f"a refund of {-difference} exceeds the auto-approval ceiling of {ceiling}",
        )
    return AuthResult(Decision.ALLOW, "the price difference can be settled")


def authorize_address(address: dict) -> AuthResult:
    missing = [k for k in _ADDRESS_REQUIRED if not str(address.get(k) or "").strip()]
    if missing:
        return AuthResult(Decision.DENY, f"the address is missing: {', '.join(missing)}")
    if any("[REDACTED" in str(v) for v in address.values()):
        # the privacy filter hid part of what the customer typed - never
        # store a placeholder as an address
        return AuthResult(
            Decision.DENY,
            "part of the address was hidden by the privacy filter - ask the customer "
            "to send the full address again",
        )
    return AuthResult(Decision.ALLOW, "complete address")


def authorize_default_address_change(customer: "Customer", address: dict) -> AuthResult:
    if not customer.verified:
        return AuthResult(
            Decision.DENY,
            "this account is not verified, so the profile address cannot be changed "
            "through support",
        )
    return authorize_address(address)
