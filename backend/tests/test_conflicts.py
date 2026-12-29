"""What happens when two specialists want different things. The rules are code
(app/policy/conflicts.py), so this is a table: who asked for what, what runs."""

from decimal import Decimal

from app.policy.conflicts import reconcile

CANCEL, RETURN, REFUND = "request_cancellation", "initiate_return", "request_refund"
SWAP, EXCHANGE = "modify_order_items", "exchange_order_items"
ADDRESS, INVESTIGATE = "change_order_address", "open_carrier_investigation"


def _wants(tool, order="ORD-1", **args):
    if tool == RETURN:
        args = {"sku": "SKU-1"} | args
    if tool == REFUND:
        args = {"txn_ref": f"TXN-{order}", "amount": "500", "reason": "x"} | args
    else:
        args["order_number"] = order
    return {"tool": tool, "args": args, "result": {"proposed": True, "order_number": order}}


def _saw(tool, status):
    return {"tool": tool, "args": {"order_number": "ORD-1"},
            "result": {"order_number": "ORD-1", "status": status}}


def _reconcile(reports: dict, reads: dict | None = None):
    reads = reads or {}
    return reconcile(
        [
            {
                "agent": agent, "tool_results": reads.get(agent, []), "note": None,
                "proposals": [
                    {**p, "agent": agent, "id": f"{agent}:{i}"} for i, p in enumerate(proposals)
                ],
                "tool_calls": 1, "budget": 3,
            }
            for agent, proposals in reports.items()
        ],
        refund_ceiling=Decimal("1000"),
    )


# (what each specialist wants, what runs, the rules used)
TABLE = [
    ({"orders": [_wants(CANCEL)], "payments": [_wants(REFUND, "ORD-2")]}, [CANCEL, REFUND], []),
    ({"orders": [_wants(SWAP), _wants(ADDRESS)]}, [SWAP, ADDRESS], []),
    ({"orders": [_wants(CANCEL)], "payments": [_wants(REFUND)]},
     [CANCEL], ["cancel_covers_refund"]),
    ({"orders": [_wants(RETURN)], "payments": [_wants(REFUND)]},
     [RETURN], ["return_covers_refund"]),
    ({"orders": [_wants(CANCEL), _wants(SWAP), _wants(ADDRESS)]},
     [CANCEL], ["cancel_over_address_change", "cancel_over_item_change"]),
    ({"logistics": [_wants(INVESTIGATE), _wants(RETURN)], "payments": [_wants(REFUND)]},
     [INVESTIGATE], ["investigation_before_refund", "investigation_before_return"]),
    ({"logistics": [_wants(INVESTIGATE)], "orders": [_wants(EXCHANGE)]},
     [INVESTIGATE], ["investigation_before_exchange"]),
    ({"orders": [_wants(RETURN)], "logistics": [_wants(RETURN)]}, [RETURN], ["same_action_once"]),
    ({"orders": [_wants(EXCHANGE)], "logistics": [_wants(EXCHANGE)]},
     [EXCHANGE], ["same_action_once"]),
]


def test_who_wins():
    for wants, runs, rules in TABLE:
        result = _reconcile(wants)
        assert [p["tool"] for p in result.commit] == runs, wants
        assert sorted(c["rule"] for c in result.conflicts) == rules, wants
        assert result.escalate is None, wants
        assert result.commit[0]["agent"] == next(iter(wants)), wants
        if rules != ["same_action_once"]:  # whatever lost is still on the record
            asked = sum(len(p) for p in wants.values())
            skipped = [r for r in result.tool_results if r["result"].get("skipped")]
            assert len(skipped) == asked - len(runs), wants


def test_an_exchange_and_a_return_need_a_person():
    result = _reconcile({"orders": [_wants(EXCHANGE)], "logistics": [_wants(RETURN)]})
    assert result.escalate == ("agent_conflict", "P2") and result.commit == []


def test_refunds_are_added_up_against_the_ceiling():
    for amount, waiting in [
        ("600", {"TXN-ORD-1", "TXN-ORD-2"}), ("300", set()), ("a lot", set()),
    ]:
        refunds = [_wants(REFUND, order, amount=amount) for order in ("ORD-1", "ORD-2")]
        result = _reconcile({"payments": refunds})
        assert len(result.commit) == 2 and result.force_approval == waiting


def test_the_carrier_is_believed_about_the_parcel():
    def compare(order_status, parcel_status):
        return _reconcile(
            {"orders": [_wants(RETURN)], "logistics": []},
            {"orders": [_saw("get_order", order_status)],
             "logistics": [_saw("track_shipment", parcel_status)]},
        )

    agree = compare("shipped", "in_transit")
    assert agree.conflicts == [] and len(agree.commit) == 1
    assert [r["agent"] for r in agree.tool_results] == ["orders", "logistics"]

    differ = compare("delivered", "in_transit")
    assert differ.conflicts[0]["rule"] == "carrier_is_truth_for_parcel"
    # a change planned on the wrong story is held back, not sent to a person
    assert differ.commit == [] and differ.escalate is None
    note = next(r for r in differ.tool_results if r["tool"] == "reconcile")
    assert note["result"]["carrier_status"] == "in_transit"
