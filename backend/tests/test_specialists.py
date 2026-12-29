"""Which specialists work a message, and what each may do. Pure functions."""

from app.agent.specialists import (
    GENERALIST,
    SPECIALISTS,
    all_tools,
    pick_specialists,
    prompt_for,
    tool_budget,
    tools_for,
)
from app.config import settings


def test_who_works_on_what():
    for primary, secondary, team in [
        ("refund_request", None, ["payments"]),
        ("order_status", None, ["logistics"]),
        ("order_cancel", None, ["orders"]),
        ("delivery_issue", "refund_request", ["logistics", "payments"]),
        ("refund_request", "delivery_issue", ["payments", "logistics"]),
        ("refund_status", "payment_failed", ["payments"]),  # same owner, one specialist
        ("policy_question", None, []),
        ("unknown", None, []),
    ]:
        assert pick_specialists(primary, secondary) == team, (primary, secondary)

    for size in range(4):  # the shared limit holds however many work on it
        assert sum(tool_budget(size)) == (settings.max_tool_calls if size else 0)


def test_only_payments_can_touch_money():
    assert [n for n in SPECIALISTS if "request_refund" in tools_for(n)] == ["payments"]
    assert "request_cancellation" not in tools_for("payments")
    assert set(tools_for(GENERALIST)) == set(all_tools())
    assert prompt_for(GENERALIST) == "act"
    assert all(prompt_for(name) == f"specialist_{name}" for name in SPECIALISTS)
