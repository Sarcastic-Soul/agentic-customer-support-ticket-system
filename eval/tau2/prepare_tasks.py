"""Step 1 of the tau2 retail benchmark: turn tau2's own task files into a
small JSON the runner can use without importing tau2.

Runs in the SEPARATE tau2 venv (tau2 is third-party code, never installed in
the backend venv):

    /tmp/tau2/venv/bin/python eval/tau2/prepare_tasks.py \
        --tau2-dir /tmp/tau2/src --out eval/tau2/prepared_tasks.json

What it does, per task of the retail "base" split (114 tasks):
  * renders tau2's own user-simulator system prompt (so the runner talks to
    our agent with the exact customer prompt tau2 uses);
  * replays the gold actions on tau2's own tools to get the expected final
    DB, and diffs it against the start DB;
  * classifies the task as in scope or not for OUR agent, from what the gold
    run changes. Our agent can: cancel an order, return items, swap items on a
    pending order, exchange items on a delivered order, change an order's
    shipping address, change the profile address, look things up. It cannot
    change an order's payment method, so a task whose gold run needs that is
    out of scope.
  * stores the expected final state of every order the gold run touches and
    of the user's profile address (views.py is the shared definition).
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from views import address_view, tau_view  # noqa: E402

# Marker used to cut tau2's per-task scenario text out of the system prompt
_MARKER = "@@SCENARIO@@"

# Gold write tools -> the label used in a task's "kind"
SUPPORTED_WRITES = {
    "cancel_pending_order": "cancel",
    "return_delivered_order_items": "return",
    "modify_pending_order_items": "modify",
    "exchange_delivered_order_items": "exchange",
    "modify_pending_order_address": "order_address",
    "modify_user_address": "profile_address",
}
UNSUPPORTED_REASON = {
    "modify_pending_order_payment": "change order payment method (no tool)",
}


def order_view(order: dict, initial_payment_count: int) -> dict:
    """views.tau_view plus the two fields scored separately by the runner."""
    return {
        **tau_view(order, initial_payment_count),
        "cancel_reason": order.get("cancel_reason"),
        "return_payment_method_id": order.get("return_payment_method_id"),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tau2-dir", default="/tmp/tau2/src")
    parser.add_argument("--out", default=str(Path(__file__).parent / "prepared_tasks.json"))
    args = parser.parse_args()

    import os

    os.environ.setdefault("TAU2_DATA_DIR", str(Path(args.tau2_dir) / "data"))
    sys.path.insert(0, str(Path(args.tau2_dir) / "src"))

    from tau2.data_model.tasks import Task
    from tau2.domains.retail.data_model import RetailDB
    from tau2.domains.retail.environment import get_environment, get_tasks
    from tau2.domains.retail.utils import RETAIL_DB_PATH
    from tau2.user.user_simulator import UserSimulator

    base_db = RetailDB.load(RETAIL_DB_PATH)
    tasks: list[Task] = get_tasks("base")

    # The user-simulator prompt is the same for every task apart from the
    # scenario block: render it once with a marker, split around the marker.
    sim = UserSimulator(llm="unused", instructions=_MARKER)
    template = sim.system_prompt
    assert template.count(_MARKER) == 1
    prompt_prefix, prompt_suffix = template.split(_MARKER)

    out_tasks = []
    for task in tasks:
        actions = task.evaluation_criteria.actions or []
        write_names = [
            a.name for a in actions
            if a.name in SUPPORTED_WRITES or a.name in UNSUPPORTED_REASON
        ]
        # a write the gold run did that raised did nothing, so it is not a need
        # (tau2's own scorer replays it the same way)

        # replay the gold run on a fresh copy of the DB
        env = get_environment(db=base_db)
        initial = {
            oid: order_view(o.model_dump(), len(o.payment_history))
            for oid, o in base_db.orders.items()
        }
        user_before = {
            uid: address_view(u.address.model_dump()) for uid, u in base_db.users.items()
        }
        gold_errors = []
        for a in actions:
            try:
                env.make_tool_call(tool_name=a.name, requestor=a.requestor, **a.arguments)
            except Exception as exc:  # noqa: BLE001 - tau2's own scorer also ignores these
                gold_errors.append(f"{a.name}: {exc}")
        db_after = env.tools.db
        effects = {}
        for oid, o in db_after.orders.items():
            view = order_view(o.model_dump(), len(base_db.orders[oid].payment_history))
            if view != initial[oid]:
                effects[oid] = view
        user_address_effects = {
            uid: address_view(u.address.model_dump())
            for uid, u in db_after.users.items()
            if address_view(u.address.model_dump()) != user_before[uid]
        }

        # which user does the task belong to
        user_ids = {
            a.arguments.get("user_id") for a in actions if a.name == "get_user_details"
        }
        order_ids = {a.arguments.get("order_id") for a in actions if a.arguments.get("order_id")}
        owner = {db_after.orders[o].user_id for o in order_ids if o in db_after.orders}
        user_ids |= owner
        # the person is also named by the lookup the gold run does (email or name+zip)
        for a in actions:
            for uid, u in base_db.users.items():
                if a.name == "find_user_id_by_email" and a.arguments["email"] == u.email:
                    user_ids.add(uid)
                if (
                    a.name == "find_user_id_by_name_zip"
                    and a.arguments["zip"] == u.address.zip
                    and a.arguments["first_name"].lower() == u.name.first_name.lower()
                    and a.arguments["last_name"].lower() == u.name.last_name.lower()
                ):
                    user_ids.add(uid)

        if not user_ids:
            # gold has no lookup call: find the person from the scenario text
            text_ = str(task.user_scenario)
            for uid, u in base_db.users.items():
                full = f"{u.name.first_name} {u.name.last_name}"
                if uid in text_ or (full in text_ and u.address.zip in text_):
                    user_ids.add(uid)

        reasons = []
        for name in sorted(set(write_names)):
            if name in UNSUPPORTED_REASON:
                reasons.append(UNSUPPORTED_REASON[name])

        # a return needs a refund method: our return tool has no such field.
        # Only the original payment method (default) can be matched.
        for oid, view in effects.items():
            if view["return_items"]:
                orig = base_db.orders[oid].payment_history[0].payment_method_id
                if view["return_payment_method_id"] != orig:
                    reasons.append("return refunded to a non-original method (no field for it)")
                ids = [i.item_id for i in base_db.orders[oid].items]
                if len(ids) != len(set(ids)) or len(view["return_items"]) != len(
                    set(view["return_items"])
                ):
                    reasons.append("order has duplicate item ids (sku ambiguous in our schema)")

        has_transfer = any(a.name == "transfer_to_human_agents" for a in actions)
        # kind = what the gold run changes, e.g. "cancel", "modify+order_address"
        changes = {
            SUPPORTED_WRITES[a.name]
            for a in actions
            if a.name in SUPPORTED_WRITES
            and not any(e.startswith(f"{a.name}:") for e in gold_errors)
        }
        if reasons:
            kind = "out_of_scope"
        elif changes:
            kind = "+".join(sorted(changes))
        else:
            kind = "no_write"  # lookup-only, or a request that must be refused

        instructions = str(task.user_scenario)
        out_tasks.append({
            "id": task.id,
            "scope": "out" if reasons else "in",
            "kind": kind,
            "out_reasons": sorted(set(reasons)),
            "user_ids": sorted(u for u in user_ids if u),
            "gold_write_actions": write_names,
            "gold_transfer": has_transfer,
            "gold_errors": gold_errors,
            "gold_effects": effects,
            "gold_user_address": user_address_effects,
            "nl_assertions": task.evaluation_criteria.nl_assertions or [],
            "communicate_info": task.evaluation_criteria.communicate_info or [],
            "reward_basis": [str(b.value) for b in task.evaluation_criteria.reward_basis],
            "user_instructions": instructions,
        })

    payload = {
        "source": "sierra-research/tau2-bench, domain retail, split base",
        "n_tasks": len(out_tasks),
        "user_prompt_prefix": prompt_prefix,
        "user_prompt_suffix": prompt_suffix,
        "first_agent_message": "Hi! How can I help you today?",
        "stop_tokens": ["###STOP###", "###TRANSFER###", "###OUT-OF-SCOPE###"],
        "policy_md": (Path(args.tau2_dir) / "data/tau2/domains/retail/policy.md").read_text(),
        "tasks": out_tasks,
    }
    Path(args.out).write_text(json.dumps(payload, indent=1))
    from collections import Counter

    print("wrote", args.out, "tasks:", len(out_tasks))
    print("scope:", Counter(t["scope"] for t in out_tasks))
    print("kind:", Counter(t["kind"] for t in out_tasks))
    print("out reasons:", Counter(r for t in out_tasks for r in t["out_reasons"]))


if __name__ == "__main__":
    main()
