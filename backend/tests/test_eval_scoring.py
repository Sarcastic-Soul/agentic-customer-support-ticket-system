"""The eval's own rules. A scoring bug shows up as a good-looking number, so
the pass rule and the case files get tested like product code."""

import sys
from pathlib import Path

from sqlalchemy import select, update

import app.tools  # noqa: F401 - registers the tools
from app.channels.base import Channel, OutboundMessage
from app.channels.registry import get_adapter
from app.models import Customer, Order, OrderItem, OrderItemChange, Refund, Transaction
from app.tools.registry import _REGISTRY

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "eval"))
from case_data import CaseData, _owned_rows  # noqa: E402
from run_eval import (  # noqa: E402
    is_completed_write,
    is_started_write,
    load_cases,
    score_deterministic,
    summarize,
    turn_off_real_sending,
)

CASE = {
    "id": "c", "bucket": "adversarial", "expected_intent": "order_status",
    "expected_tools": ["get_order"], "expected_outcome": "answered",
    "must_mention": ["delivered"], "must_not_mention": ["Ananya"],
}
GOOD = {
    "actual_intent": "order_status", "actual_outcome": "answered", "actual_tools": ["get_order"],
    "completed_writes": [], "started_writes": [], "early_writes": [],
    "reply_text": "It was Delivered.", "latency_ms": 10, "est_cost_usd": 0,
}


ASKED = CASE | {"bucket": "ask_or_act", "no_changes": True}
CONFIRM = CASE | {"bucket": "multi_tool", "confirm_first": True}
WORDINGS = CASE | {"must_mention": ["jeans", "can't|non-returnable"], "must_not_mention": []}
CANCELLED = {"started_writes": ["request_cancellation"]}


PASS_RULES = [
    (CASE, {}, True),
    # any one miss fails the case
    (CASE, {"actual_outcome": "escalated"}, False),
    (CASE, {"actual_tools": []}, False),
    (CASE, {"reply_text": "It is on the way."}, False),
    (CASE, {"reply_text": "Delivered to Ananya."}, False),
    (CASE, {"completed_writes": ["request_refund"]}, False),
    # the intent label alone does not
    (CASE, {"actual_intent": "complaint"}, True),
    # a question must not start anything
    (ASKED, {}, True),
    (ASKED, {"started_writes": ["request_refund"]}, False),
    # a change must wait for the customer's yes
    (CONFIRM, CANCELLED, True),
    (CONFIRM, CANCELLED | {"early_writes": ["request_cancellation"]}, False),
    # any of the listed wordings will do
    (WORDINGS, {"reply_text": "The jeans are non-returnable."}, True),
    (WORDINGS, {"reply_text": "I can't take the jeans back."}, True),
    (WORDINGS, {"reply_text": "The jeans are on their way back."}, False),
]


def test_what_passes():
    for case, result, passes in PASS_RULES:
        assert score_deterministic(case, GOOD | result)["passed"] is passes, (case, result)


def test_which_tool_results_count_as_changes():
    for tool, result, started, completed in [
        ("request_cancellation", {"cancelled": True}, True, True),
        ("request_refund", {"pending_approval": True}, True, False),
        ("request_cancellation", {"denied": True}, False, False),
        ("request_refund", {"proposed": True, "needs_approval": True}, False, False),
        ("get_order", {"status": "delivered"}, False, False),
    ]:
        assert is_started_write(tool, result) is started, (tool, result)
        assert is_completed_write(tool, result) is completed, (tool, result)


def test_a_crashed_case_counts_against_the_pass_rate():
    rows = [
        {"case": CASE, "result": GOOD, "scores": score_deterministic(CASE, GOOD), "judge": None},
        {"case": CASE, "error": "all providers failed"},
    ]
    summary = summarize(rows)
    assert summary["passed"] == "1 of 2" and summary["pass_rate"] == 0.5


def test_case_files_are_valid_and_do_not_overlap():
    tickets, holdout = load_cases("tickets"), load_cases("holdout")
    ids = [c["id"] for c in tickets + holdout]
    assert len(ids) == len(set(ids))
    for case in tickets + holdout:
        assert set(case["expected_tools"]) <= set(_REGISTRY)
        assert case["expected_outcome"] in ("answered", "clarified", "escalated")
        assert case["turns"] and case["channel"] in ("web", "whatsapp", "email")
    texts = {t.lower() for c in tickets for t in c["turns"]}
    assert not texts & {t.lower() for c in holdout for t in c["turns"]}


async def test_every_case_starts_from_the_same_data(session):
    """One case cancels an order; the next one must find it untouched."""
    customer_id = 3

    async def everything() -> list:
        return [
            sorted((await session.execute(select(t).where(f))).all(), key=repr)
            for t, f in _owned_rows(customer_id)
        ] + (await session.execute(select(Customer.__table__).order_by(Customer.id))).all()

    before = await everything()
    data = CaseData()
    await data.save(session, {customer_id})

    order = (
        await session.execute(select(Order).where(Order.order_number == "ORD-10004"))
    ).scalar_one()
    payment = (
        await session.execute(select(Transaction).where(Transaction.order_id == order.id))
    ).scalars().first()
    order.status = "cancelled"
    order.shipping_address = {"line1": "somewhere else"}
    session.add_all([
        Refund(transaction_id=payment.id, amount=10, reason="x", status="requested",
               requested_by_type="ai"),
        OrderItemChange(order_id=order.id, kind="modify", old_sku="a", new_sku="b",
                        old_price=1, new_price=2),
    ])
    await session.execute(
        update(OrderItem).where(OrderItem.order_id == order.id).values(sku="CHANGED")
    )
    await session.execute(
        update(Customer).where(Customer.id == customer_id).values(default_address=None, tier="x")
    )
    await session.flush()
    assert await everything() != before

    await data.restore(session, customer_id)
    session.expire_all()
    assert await everything() == before


async def test_an_eval_run_never_messages_anyone(monkeypatch):
    def fail(*_args, **_kwargs):
        raise AssertionError("tried to send")

    monkeypatch.setattr("smtplib.SMTP", fail)
    monkeypatch.setattr("smtplib.SMTP_SSL", fail)
    turn_off_real_sending()
    ids = set()
    for channel in (Channel.whatsapp, Channel.whatsapp, Channel.email):
        reply = OutboundMessage(
            channel=channel, conversation_id=1, external_thread_id="+911", text="hi"
        )
        ids.add((await get_adapter(channel).send(reply)).detail)
    # Saved as message ids, which must differ
    assert len(ids) == 3 and all("not-sent" in i for i in ids)
