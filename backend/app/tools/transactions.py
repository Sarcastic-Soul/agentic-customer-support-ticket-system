from datetime import date, timedelta
from decimal import Decimal

from pydantic import BaseModel, Field
from sqlalchemy import select

from app.models import Order, OrderItem, Refund, Transaction
from app.policy.authorize import Decision, authorize_refund
from app.tools.context import ToolContext
from app.tools.orders import OrderNumberArgs, get_order_scoped
from app.tools.registry import register_tool

FAILURE_EXPLANATIONS = {
    "insufficient_funds": "The card/account did not have enough balance to complete the payment.",
    "card_declined": "The issuing bank declined the transaction.",
    "gateway_timeout": "The payment gateway timed out before confirming the transaction.",
}


async def _get_txn_scoped(ctx: ToolContext, txn_ref: str) -> Transaction | None:
    result = await ctx.session.execute(
        select(Transaction).where(
            Transaction.txn_ref == txn_ref, Transaction.customer_id == ctx.customer_id
        )
    )
    return result.scalar_one_or_none()


async def _has_matching_failed_or_duplicate(ctx: ToolContext, txn: Transaction) -> bool:
    """A refund only auto-approves against a *fault* - a failed payment that
    still shows a charge on the customer's end, or a genuine duplicate
    capture. Never against "the customer just wants their money back".
    """
    if txn.order_id is None:
        return False
    siblings = (
        await ctx.session.execute(
            select(Transaction).where(
                Transaction.order_id == txn.order_id, Transaction.id != txn.id
            )
        )
    ).scalars().all()
    if any(s.status == "failed" for s in siblings):
        return True
    captured_payments = [
        s for s in siblings if s.type == "payment" and s.status == "captured"
    ] + ([txn] if txn.type == "payment" and txn.status == "captured" else [])
    return len(captured_payments) > 1


class TxnRefArgs(BaseModel):
    txn_ref: str = Field(description="Transaction reference, e.g. 'TXN-88213'")


class RequestRefundArgs(BaseModel):
    txn_ref: str
    amount: Decimal = Field(description="Amount to refund")
    reason: str


@register_tool(
    "get_transaction", "Get detail for one of the customer's own transactions.", TxnRefArgs
)
async def get_transaction(ctx: ToolContext, txn_ref: str) -> dict:
    txn = await _get_txn_scoped(ctx, txn_ref)
    if txn is None:
        return {"error": "transaction_not_found"}
    return {
        "txn_ref": txn.txn_ref,
        "type": txn.type,
        "method": txn.method,
        "amount": str(txn.amount),
        "currency": txn.currency,
        "status": txn.status,
        "failure_code": txn.failure_code,
        "created_at": txn.created_at.isoformat(),
    }


@register_tool(
    "list_transactions_for_order",
    "List all transactions (payments, refunds) for one of the customer's own orders.",
    OrderNumberArgs,
)
async def list_transactions_for_order(ctx: ToolContext, order_number: str) -> dict:
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}
    txns = (
        await ctx.session.execute(select(Transaction).where(Transaction.order_id == order.id))
    ).scalars().all()
    return {
        "transactions": [
            {"txn_ref": t.txn_ref, "type": t.type, "status": t.status, "amount": str(t.amount)}
            for t in txns
        ]
    }


@register_tool(
    "get_refund_status",
    "Get the status of a refund on one of the customer's own transactions.",
    TxnRefArgs,
)
async def get_refund_status(ctx: ToolContext, txn_ref: str) -> dict:
    txn = await _get_txn_scoped(ctx, txn_ref)
    if txn is None:
        return {"error": "transaction_not_found"}
    refund = (
        # a payment can have a rejected refund and a newer one
        await ctx.session.execute(
            select(Refund).where(Refund.transaction_id == txn.id)
            .order_by(Refund.id.desc()).limit(1)
        )
    ).scalar_one_or_none()
    if refund is None:
        return {"error": "no_refund_on_this_transaction"}
    return {
        "status": refund.status,
        "amount": str(refund.amount),
        "expected_credit_by": refund.expected_credit_by.isoformat()
        if refund.expected_credit_by
        else None,
    }


@register_tool(
    "explain_payment_failure",
    "Explain why one of the customer's own payments failed.",
    TxnRefArgs,
)
async def explain_payment_failure(ctx: ToolContext, txn_ref: str) -> dict:
    txn = await _get_txn_scoped(ctx, txn_ref)
    if txn is None:
        return {"error": "transaction_not_found"}
    if txn.status != "failed":
        return {"error": "transaction_did_not_fail", "status": txn.status}
    return {
        "failure_code": txn.failure_code,
        "explanation": FAILURE_EXPLANATIONS.get(txn.failure_code, "Unknown failure reason."),
        "amount_charged": "0.00 - failed transactions are never captured, nothing was deducted",
    }


@register_tool(
    "request_refund",
    "Request a refund on one of the customer's own transactions. Auto-approved "
    "up to the policy ceiling when there is a matching failed or duplicate "
    "charge; anything else goes to the human approval queue and the customer "
    "is told it is under review. Asking again does not change the outcome.",
    RequestRefundArgs,
    write=True,
)
async def request_refund(ctx: ToolContext, txn_ref: str, amount: Decimal, reason: str) -> dict:
    txn = await _get_txn_scoped(ctx, txn_ref)
    if txn is None:
        return {"error": "transaction_not_found"}
    order = await ctx.session.get(Order, txn.order_id) if txn.order_id else None
    order_number = order.order_number if order else None

    if amount <= 0 or amount > txn.amount:
        return {
            "denied": True, "order_number": order_number,
            "reason": f"refund amount must be above 0 and at most the payment amount {txn.amount}",
        }

    existing = (
        await ctx.session.execute(
            select(Refund).where(Refund.transaction_id == txn.id, Refund.status != "rejected")
        )
    ).scalars().first()
    if existing is not None:
        # Same customer asking twice, or two turns both deciding to refund -
        # one payment gets one refund.
        return {
            "denied": True, "order_number": order_number, "refund_id": existing.id,
            "reason": f"a refund for this payment already exists (status: {existing.status})",
        }

    has_matching = await _has_matching_failed_or_duplicate(ctx, txn)
    decision = authorize_refund(amount, has_matching)
    needs_approval = decision.decision != Decision.ALLOW or ctx.force_approval

    if ctx.propose_only:
        return {
            "proposed": True, "order_number": order_number, "needs_approval": needs_approval,
            "reason": decision.reason,
            "would": f"refund {amount} on {txn_ref}"
            + (" (sent for human approval)" if needs_approval else ""),
        }

    # authorize() still decides - the model can ask for any refund, but
    # only one inside the ceiling with a matching fault is approved here.
    # Anything else becomes a request a human approves or rejects from the
    # console's approval queue, which is far less work for them than taking
    # over the whole conversation (see docs/decisions/0007-fewer-handoffs.md).
    refund = Refund(
        transaction_id=txn.id,
        ticket_id=ctx.ticket_id or None,
        amount=amount,
        reason=reason,
        status="requested" if needs_approval else "approved",
        requested_by_type="ai",
        requested_by_id=str(ctx.run_id),
        expected_credit_by=None if needs_approval else date.today() + timedelta(days=7),
    )
    ctx.session.add(refund)
    await ctx.session.flush()
    if needs_approval:
        return {
            "pending_approval": True, "refund_id": refund.id, "order_number": order_number,
            "status": "awaiting human approval",
            "reason": decision.reason if decision.decision != Decision.ALLOW
            else "several refunds together pass the auto-approval ceiling",
        }
    return {
        "approved": True, "refund_id": refund.id, "order_number": order_number,
        "status": refund.status, "expected_credit_by": refund.expected_credit_by.isoformat(),
    }


@register_tool(
    "generate_invoice",
    "Get the invoice for one of the customer's own orders: items, total, payments and refunds.",
    OrderNumberArgs,
)
async def generate_invoice(ctx: ToolContext, order_number: str) -> dict:
    """The invoice as data for the reply to lay out. There is no PDF and so no
    link - an address that leads nowhere is worse than none. `how_to_send` says
    so in the result: without it the reply guessed ("it's on its way", "I can't
    send it") and the fact-check rightly turned every guess down."""
    order = await get_order_scoped(ctx, order_number)
    if order is None:
        return {"error": "order_not_found"}

    items = (
        await ctx.session.execute(
            select(OrderItem).where(OrderItem.order_id == order.id).order_by(OrderItem.id)
        )
    ).scalars().all()
    transactions = (
        await ctx.session.execute(
            select(Transaction)
            .where(Transaction.order_id == order.id, Transaction.customer_id == ctx.customer_id)
            .order_by(Transaction.created_at)
        )
    ).scalars().all()
    return {
        "how_to_send": (
            "These details are the whole invoice. Write them out in the reply: that is how "
            "the customer gets it. There is no PDF or file, and nothing is sent separately."
        ),
        "order_number": order.order_number,
        "order_date": order.placed_at.date().isoformat(),
        "order_status": order.status,
        "currency": order.currency,
        "items": [
            {
                "name": item.name, "qty": item.qty, "unit_price": str(item.unit_price),
                "line_total": str(item.unit_price * item.qty),
            }
            for item in items
        ],
        "total": str(order.total_amount),
        "transactions": [
            {
                "txn_ref": txn.txn_ref, "type": txn.type, "method": txn.method,
                "amount": str(txn.amount), "status": txn.status,
            }
            for txn in transactions
        ],
    }
