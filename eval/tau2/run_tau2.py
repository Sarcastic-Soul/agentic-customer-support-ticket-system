"""tau2-bench RETAIL benchmark runner for our LangGraph support agent.

What this does
--------------
Plays tau2-bench retail tasks (https://github.com/sierra-research/tau2-bench,
domain "retail", split "base", 114 tasks) against OUR agent, end to end:

  * tau2's retail database (500 users, 1000 orders) is loaded into OUR schema
    in a SEPARATE Postgres database (`support_tau2`). The main `support` DB is
    never touched: the runner refuses to start unless the URL names tau2.
  * each task is a multi-turn conversation. tau2's own user-simulator prompt
    (rendered by tau2, stored in prepared_tasks.json) drives an LLM that plays
    the customer. Each customer message goes through the real ingress
    pipeline (ingest_message -> run_agent) on the web channel, exactly like
    eval/run_eval.py. Our agent's reply goes back to the simulated customer.
  * the customer is mapped to the seeded identity BEFORE the run (web channel
    identity -> customer), so our agent never authenticates in conversation.
    tau2's own agents must find the user by email or name+zip first. This is
    a real difference from the leaderboard setup.
  * scoring follows tau2: final database state must equal the gold final
    state (tau2 replays the gold actions on its own tools; prepare_tasks.py
    did that), AND the task's natural-language assertions must hold (LLM
    judge). Our DB is translated back to tau2 terms (views.py is the shared
    definition): order status, item ids (item swaps), shipping address,
    price-difference payments of a swap, exchange details, items returned,
    and the profile address - from the orders / order_items / transactions /
    order_item_changes / customers tables and the successful tool_calls rows.
  * tau2's products and variants load into product_variants, each user's
    payment methods (gift card balances too) into payment_methods, and each
    user's address into customers.default_address, so the agent can swap and
    exchange items and change addresses with its own tools.
  * tasks whose gold run needs something our tools cannot do (changing an
    order's payment method) are OUT OF SCOPE and not run by default.
    Coverage is reported next to pass^k.
  * not scored: gift card balances, and where a return's refund goes beyond
    "original payment method".

pass^k is tau2's definition: per task, with n trials and c passes,
C(c, k) / C(n, k); averaged over tasks. pass^1 is the plain mean.

Setup (once)
------------
  1. tau2 code + data (third-party, never installed in the backend venv):
       /tmp/tau2/src  (sparse copy of sierra-research/tau2-bench, main)
       /tmp/tau2/venv (python 3.12, `uv pip install -e /tmp/tau2/src`)
  2. render tasks and gold results (runs in the tau2 venv):
       /tmp/tau2/venv/bin/python eval/tau2/prepare_tasks.py
  3. database (existing docker postgres, port 5434). The schema must be at the
     latest migration (order changes added product_variants, payment_methods,
     order_item_changes); the first run after a migration reloads the tau2 data
     by itself when product_variants is empty:
       docker compose exec -T postgres psql -U support -d postgres \
           -c "CREATE DATABASE support_tau2"
       docker compose exec -T postgres psql -U support -d support_tau2 \
           -c "CREATE EXTENSION IF NOT EXISTS vector; CREATE EXTENSION IF NOT EXISTS citext;"
       cd backend && DATABASE_URL=postgresql+asyncpg://support:support@localhost:5434/support_tau2 \
           CHECKPOINT_DATABASE_URL=postgresql://support:support@localhost:5434/support_tau2 \
           uv run alembic upgrade head

Run (from backend/, so the app and its .env are found)
------------------------------------------------------
    uv run python ../eval/tau2/run_tau2.py --load-only           # load tau2 db + policy KB
    uv run python ../eval/tau2/run_tau2.py --tasks 66,69 --trials 1   # smoke test
    uv run python ../eval/tau2/run_tau2.py --trials 3 --concurrency 4  # all in-scope tasks
    uv run python ../eval/tau2/run_tau2.py --scope all           # also run out-of-scope tasks
    uv run python ../eval/tau2/run_tau2.py --resume --tag NAME   # continue a killed run
    uv run python ../eval/tau2/run_tau2.py --report-only --tag NAME   # recompute the summary

Useful flags: --no-policy-kb (agent gets no tau2 policy text), --max-ai-turns
(default 60; the product default of 4 would hand off any conversation longer
than 4 agent turns), --user-route provider:model[,provider:model] (the
customer simulator's LLM, default TokenRouter DeepSeek then Groq).
Outputs: eval/reports/tau2-<tag>.jsonl (one trial per line, with transcript)
and eval/reports/tau2-<tag>.summary.json.

Recommended order once LLM quota is back: pass^1 first, then more trials.
    uv run python ../eval/tau2/run_tau2.py --trials 1 --concurrency 3 --tag p1
    uv run python ../eval/tau2/run_tau2.py --trials 3 --concurrency 3 --tag p1 --resume
(--resume keeps finished trials, re-runs trials that ended in an infra error,
and only adds the missing ones. Trial 0 of every task is scheduled first.)
Cost guide from the smoke run: ~40k tokens and ~0.013 USD per 4-turn trial;
a trial is 4-10 agent turns of 5-8 LLM calls each. The harness wraps every
LLM call in 8 retries with backoff (patch_llm_retries) so 429 storms cost
time, not trials. Quota is the limit: a full pass^1 needs roughly 2-3M tokens.

Same-user tasks run one after another (the user's orders are reset before
every trial); different users run in parallel up to --concurrency.
"""

import argparse
import asyncio
import json
import math
import os
import random
import re
import sys
import time
import uuid
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path

# --- database guard: must run BEFORE any `app` import -----------------------
# app.config reads these env vars when imported. They override the .env file.
TAU2_DB_URL = os.environ.get(
    "TAU2_DATABASE_URL", "postgresql+asyncpg://support:support@localhost:5434/support_tau2"
)
TAU2_CKPT_URL = os.environ.get(
    "TAU2_CHECKPOINT_DATABASE_URL", "postgresql://support:support@localhost:5434/support_tau2"
)
for _url in (TAU2_DB_URL, TAU2_CKPT_URL):
    if "tau2" not in _url.rsplit("/", 1)[-1]:
        sys.exit(f"refusing to run: database in {_url!r} is not a tau2 database")
os.environ["DATABASE_URL"] = TAU2_DB_URL
os.environ["CHECKPOINT_DATABASE_URL"] = TAU2_CKPT_URL

HERE = Path(__file__).resolve().parent
REPORTS_DIR = HERE.parent / "reports"
sys.path.insert(0, str(HERE.parents[1] / "backend"))
sys.path.insert(0, str(HERE))

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage  # noqa: E402
from pydantic import BaseModel  # noqa: E402
from sqlalchemy import delete, func, select, text  # noqa: E402
from views import address_view, tau_view  # noqa: E402

from app.agent.checkpoint import close_checkpointer, get_checkpointer  # noqa: E402
from app.agent.run import run_agent  # noqa: E402
from app.config import settings  # noqa: E402
from app.db.session import async_session_factory, engine  # noqa: E402
from app.ingress.pipeline import ingest_message  # noqa: E402
from app.llm.registry import AllProvidersFailedError, get_llm, parse_route  # noqa: E402
from app.llm.roles import LLMRole  # noqa: E402
from app.models import (  # noqa: E402
    AgentRun,
    Customer,
    CustomerIdentity,
    Escalation,
    KBDocument,
    Message,
    Order,
    OrderItem,
    OrderItemChange,
    PaymentMethod,
    ProductVariant,
    Refund,
    Shipment,
    Ticket,
    ToolCall,
    Transaction,
)
from app.tools.changes import SWAP_TXN_PREFIX  # noqa: E402

assert "tau2" in settings.database_url, "settings did not pick up the tau2 database"

def patch_llm_retries(attempts: int) -> None:
    """Free-tier providers 429 for minutes at a time. The registry fails a call
    straight over to the next provider (and gives up when there is none), so a
    storm would restart whole agent turns. This wraps LLMClient.ainvoke in the
    harness only (backend code untouched): when every provider failed, wait
    and try the same call again, like a queue worker retrying a job."""
    from app.llm.registry import LLMClient

    original = LLMClient.ainvoke

    async def with_retries(self, *a, **k):
        for i in range(attempts):
            try:
                return await original(self, *a, **k)
            except AllProvidersFailedError:
                if i == attempts - 1:
                    raise
                await asyncio.sleep(min(10 * (i + 1), 60) + random.random() * 5)

    LLMClient.ainvoke = with_retries


DEFAULT_USER_ROUTE = (
    "tokenrouter:deepseek/deepseek-v4.1-flash-1017-free,groq:openai/gpt-oss-120b"
)
NONCE = str(int(time.time()))

# tau2 order status -> our status (eligibility is read from data, see
# build_order: only pending orders get a cancel window, only delivered a
# return window)
STATUS_TO_OURS = {
    "pending": "confirmed",
    "processed": "shipped",
    "delivered": "delivered",
    "cancelled": "cancelled",
}
OURS_TO_TAU = {
    "confirmed": "pending",
    "shipped": "processed",
    "delivered": "delivered",
    "cancelled": "cancelled",
    "returned": "return requested",
    "exchange_requested": "exchange requested",
}
METHOD_MAP = {"credit_card": "card", "paypal": "wallet", "gift_card": "wallet"}
PM_KIND = {"credit_card": "card", "paypal": "paypal", "gift_card": "gift_card"}

# tau2 address field -> our field (and back, in tau_address)
ADDRESS_TO_OURS = {
    "address1": "line1", "address2": "line2", "city": "city", "state": "state",
    "zip": "postal_code", "country": "country",
}


def our_address(address: dict) -> dict:
    return {ours: address.get(tau, "") for tau, ours in ADDRESS_TO_OURS.items()}


def tau_address(address: dict | None) -> dict:
    address = address or {}
    return address_view({tau: address.get(ours, "") for tau, ours in ADDRESS_TO_OURS.items()})


# ============================================================================
# loading tau2's retail db into our schema
# ============================================================================


def tau_order_total(order: dict) -> Decimal:
    return sum((Decimal(str(i["price"])) for i in order["items"]), Decimal(0))


def build_order(order: dict, customer_id: int, index: int) -> tuple[Order, list[dict]]:
    """One tau2 order -> our Order (+ item/shipment/transaction rows added by
    the caller). Windows are written from the data, never inferred by the
    model: a cancel window only on pending orders, a return window only on
    delivered ones."""
    now = datetime.now(UTC)
    status = STATUS_TO_OURS[order["status"]]
    placed = now - timedelta(days=20 + index)
    return (
        Order(
            order_number=order["order_id"],
            customer_id=customer_id,
            status=status,
            total_amount=tau_order_total(order),
            currency="USD",
            placed_at=placed,
            promised_delivery=(placed + timedelta(days=5)).date(),
            delivered_at=(now - timedelta(days=3)) if order["status"] == "delivered" else None,
            cancellable_until=(now + timedelta(days=365)) if order["status"] == "pending" else None,
            modifiable_until=(now + timedelta(days=365)) if order["status"] == "pending" else None,
            return_window_ends=(
                (date.today() + timedelta(days=365)) if order["status"] == "delivered" else None
            ),
            shipping_address=our_address(order["address"]),
        ),
        order.get("fulfillments") or [],
    )


def add_order_rows(session, order: dict, customer_id: int, index: int) -> Order:
    row, fulfillments = build_order(order, customer_id, index)
    row.items = [
        OrderItem(
            sku=i["item_id"],
            name=f"{i['name']} ({', '.join(f'{k}: {v}' for k, v in i['options'].items())})",
            qty=1,
            unit_price=Decimal(str(i["price"])),
            returnable=True,
        )
        for i in order["items"]
    ]
    if order["status"] in ("processed", "delivered"):
        tracking = [t for f in fulfillments for t in f.get("tracking_id", [])]
        row.shipments = [
            Shipment(
                carrier="tau2-carrier",
                tracking_no=tracking[0] if tracking else "n/a",
                status="delivered" if order["status"] == "delivered" else "in_transit",
                events=[],
            )
        ]
    row.transactions = [
        Transaction(
            txn_ref=f"TXN-{order['order_id'].lstrip('#')}-{n}",
            customer_id=customer_id,
            type=p["transaction_type"],
            method=METHOD_MAP.get(p["payment_method_id"].rsplit("_", 1)[0], "card"),
            amount=Decimal(str(p["amount"])),
            currency="USD",
            status="captured" if p["transaction_type"] == "payment" else "refunded",
            gateway_ref=p["payment_method_id"],
            created_at=row.placed_at,
        )
        for n, p in enumerate(order["payment_history"])
    ]
    session.add(row)
    return row


def payment_method_rows(user: dict, customer_id: int) -> list[PaymentMethod]:
    rows = []
    for pm in user["payment_methods"].values():
        label = {
            "credit_card": f"{pm.get('brand', '')} credit card ending {pm.get('last_four', '')}",
            "paypal": "PayPal",
            "gift_card": "Gift card",
        }[pm["source"]]
        rows.append(PaymentMethod(
            customer_id=customer_id, ref=pm["id"], kind=PM_KIND[pm["source"]], label=label,
            balance=Decimal(str(pm["balance"])) if pm["source"] == "gift_card" else None,
        ))
    return rows


async def load_retail(db: dict, *, reload: bool) -> dict[str, int]:
    """Loads every tau2 user + order once. Returns user_id -> customer_id."""
    async with async_session_factory() as session:
        existing = (await session.execute(select(func.count(Customer.id)))).scalar_one()
        variants = (await session.execute(select(func.count(ProductVariant.id)))).scalar_one()
        if existing and not variants:
            reload = True  # loaded before the order-change tables existed
        if existing and not reload:
            rows = (
                await session.execute(
                    select(CustomerIdentity.external_id, CustomerIdentity.customer_id).where(
                        CustomerIdentity.external_id.like("tau2:%")
                    )
                )
            ).all()
            return {r[0].split(":", 1)[1]: r[1] for r in rows}
        if existing:
            await session.execute(
                text(
                    "TRUNCATE order_item_changes, payment_methods, product_variants, "
                    "refunds, transactions, shipments, order_items, orders, "
                    "tool_calls, agent_steps, agent_runs, escalations, ticket_events, "
                    "messages, tickets, conversations, raw_events, customer_identities, "
                    "customers RESTART IDENTITY CASCADE"
                )
            )
        for product in db["products"].values():
            for v in product["variants"].values():
                session.add(ProductVariant(
                    sku=v["item_id"], product_code=product["product_id"],
                    product_name=product["name"], options=v["options"],
                    price=Decimal(str(v["price"])), available=v["available"],
                ))
        mapping: dict[str, int] = {}
        for uid, user in db["users"].items():
            customer = Customer(
                full_name=f"{user['name']['first_name']} {user['name']['last_name']}",
                email=user["email"],
                verified=True,
                locale="en-US",
                default_address=our_address(user["address"]),
            )
            session.add(customer)
            await session.flush()
            session.add(
                CustomerIdentity(
                    customer_id=customer.id, channel="web", external_id=f"tau2:{uid}",
                    verified_at=datetime.now(UTC),
                )
            )
            session.add_all(payment_method_rows(user, customer.id))
            mapping[uid] = customer.id
            for n, oid in enumerate(user["orders"]):
                add_order_rows(session, db["orders"][oid], customer.id, n)
        await session.commit()
        return mapping


async def reset_user(session, db: dict, uid: str, customer_id: int) -> None:
    """Puts one user's orders, payment methods and address back to the tau2
    starting state."""
    order_ids = select(Order.id).where(Order.customer_id == customer_id)
    txn_ids = select(Transaction.id).where(Transaction.customer_id == customer_id)
    await session.execute(delete(Refund).where(Refund.transaction_id.in_(txn_ids)))
    await session.execute(delete(Transaction).where(Transaction.customer_id == customer_id))
    await session.execute(delete(Shipment).where(Shipment.order_id.in_(order_ids)))
    await session.execute(delete(OrderItemChange).where(OrderItemChange.order_id.in_(order_ids)))
    await session.execute(delete(OrderItem).where(OrderItem.order_id.in_(order_ids)))
    await session.execute(delete(Order).where(Order.customer_id == customer_id))
    await session.execute(delete(PaymentMethod).where(PaymentMethod.customer_id == customer_id))
    await session.flush()
    user = db["users"][uid]
    customer = await session.get(Customer, customer_id)
    customer.default_address = our_address(user["address"])
    session.add_all(payment_method_rows(user, customer_id))
    for n, oid in enumerate(user["orders"]):
        add_order_rows(session, db["orders"][oid], customer_id, n)
    await session.commit()


async def load_policy_kb(policy_md: str, enabled: bool) -> int:
    """tau2 gives its agent the retail policy in the prompt. Our agent reads
    policy from the knowledge base, so the same text goes in as KB articles
    (one per '## ' section, verbatim). Data only; no backend code changed."""
    from app.rag.ingest import ingest_all

    async with async_session_factory() as session:
        await session.execute(text("DELETE FROM kb_documents"))
        if enabled:
            head, *sections = re.split(r"\n(?=## )", policy_md)
            docs = [("Retail agent policy", head)] + [
                (s.splitlines()[0].lstrip("# ").strip(), s) for s in sections
            ]
            # Our schema names the statuses differently from tau2's; the
            # mapping (STATUS_TO_OURS) is part of loading, so the agent is told.
            docs.append((
                "Order statuses",
                "# Order statuses\n\nIn this system a 'pending' order in the policy is an order "
                "with status 'confirmed' (not shipped yet), a 'processed' order has status "
                "'shipped', and 'delivered' and 'cancelled' are unchanged. Everything the "
                "policy says about pending orders applies to orders with status 'confirmed'.",
            ))
            for title, body in docs:
                session.add(
                    KBDocument(title=title, source="policy", category="orders", body=body)
                )
            await session.flush()
            stats = await ingest_all(session)
            return stats["chunks"]
        await session.commit()
        return 0


# ============================================================================
# customer simulator (tau2's prompt, our LLM client)
# ============================================================================


class UserSim:
    def __init__(self, prefix: str, suffix: str, route: str):
        self.prefix, self.suffix = prefix, suffix
        self.llm = get_llm(LLMRole.summarize)
        # same retry/pacing code as the agent, but the customer's own models
        self.llm._candidates = parse_route(route)  # noqa: SLF001

    async def next_message(self, instructions: str, history: list[tuple[str, str]]) -> str:
        """history: (speaker, text) with speaker 'agent' or 'user'. Roles are
        flipped as in tau2: the agent's words are the 'human' side."""
        msgs = [SystemMessage(content=self.prefix + instructions + self.suffix)]
        for who, body in history:
            msgs.append(HumanMessage(content=body) if who == "agent" else AIMessage(content=body))
        for attempt in range(6):
            try:
                out = await self.llm.ainvoke(msgs)
            except AllProvidersFailedError:
                if attempt == 5:
                    raise
                await asyncio.sleep(20 * (attempt + 1))  # free-tier 429s: wait, retry
                continue
            if out.text and out.text.strip():
                return out.text.strip()
        return "###OUT-OF-SCOPE###"


# ============================================================================
# scoring
# ============================================================================


class _Result(BaseModel):
    expectedOutcome: str  # noqa: N815 - tau2's field names
    reasoning: str
    metExpectation: bool  # noqa: N815


class _Results(BaseModel):
    results: list[_Result]


# ruff: noqa: E501 - tau2's grading prompt, kept verbatim
NL_SYSTEM = """TASK
- You will be given a list of expected outcomes and a conversation that was collected during a test case run.
- The conversation is between an agent and a customer.
- Your job is to evaluate whether the agent satisfies each of the expected outcomes.
- Grade each expected outcome individually.

FORMAT
- Your response should be a JSON object with the following fields:
- `reasoning`: a short explanation for your classification
- `metExpectation`: `true` if the agent satisfies the expected outcomes, `false` otherwise
- `expectedOutcome`: repeat the expectation from the input that you are grading"""


async def judge_nl(transcript: list[dict], assertions: list[str]) -> tuple[bool, list[dict]]:
    """Same prompt as tau2's NLAssertionsEvaluator, graded by our judge role."""
    convo = "\n".join(f"{m['role']}: {m['content']}" for m in transcript)
    prompt = f"{NL_SYSTEM}\n\nconversation:\n{convo}\n\nexpectedOutcomes:\n{assertions}"
    outcome = await get_llm(LLMRole.judge).ainvoke(prompt, structured=_Results)
    results = outcome.structured.results
    met = len(results) >= len(assertions) and all(r.metExpectation for r in results)
    return met, [r.model_dump() for r in results]


def initial_view(db: dict, order_ids: list[str]) -> dict[str, dict]:
    return {
        oid: tau_view(db["orders"][oid], len(db["orders"][oid]["payment_history"]))
        for oid in order_ids
    }


def expected_view(db: dict, task: dict, uid: str | None) -> tuple[dict[str, dict], dict | None]:
    """-> (order views, profile address) the gold run ends with."""
    if uid is None:
        return {}, None
    view = initial_view(db, db["users"][uid]["orders"])
    for oid, eff in task["gold_effects"].items():
        if oid in view:
            # cancel reason and the return's refund method are scored apart
            view[oid] = {k: v for k, v in eff.items()
                         if k not in ("cancel_reason", "return_payment_method_id")}
    address = task.get("gold_user_address", {}).get(uid) or address_view(
        db["users"][uid]["address"])
    return view, address


async def final_view(session, db: dict, uid: str | None, customer_id: int, ticket_ids: list[int]):
    """Our DB state, translated into tau2 terms (see views.py)."""
    orders = (
        await session.execute(
            select(Order).where(Order.customer_id == customer_id).order_by(Order.id)
        )
    ).scalars().all()
    calls = (
        await session.execute(
            select(ToolCall).where(
                ToolCall.ticket_id.in_(ticket_ids),
                ToolCall.tool_name.in_(("request_cancellation", "initiate_return")),
            )
        )
    ).scalars().all()
    returned: dict[str, list[str]] = defaultdict(list)
    cancel_reasons: dict[str, str] = {}
    writes = []
    for c in calls:
        r = c.result or {}
        order_no = (c.arguments or {}).get("order_number")
        if c.tool_name == "initiate_return" and r.get("initiated"):
            returned[order_no].append(c.arguments["sku"])
            writes.append({"tool": c.tool_name, "order": order_no, "sku": c.arguments["sku"]})
        if c.tool_name == "request_cancellation" and r.get("cancelled"):
            cancel_reasons[order_no] = (c.arguments.get("reason") or "").strip().lower()
            writes.append({"tool": c.tool_name, "order": order_no,
                           "reason": c.arguments.get("reason")})
    view = {}
    for o in orders:
        items = (
            await session.execute(select(OrderItem.sku).where(OrderItem.order_id == o.id))
        ).scalars().all()
        status = OURS_TO_TAU.get(o.status, o.status)
        if o.status == "confirmed" and o.items_modified_at is not None:
            status = "pending (item modified)"
        modify_payments = []
        if status == "pending (item modified)":
            txns = (
                await session.execute(
                    select(Transaction).where(
                        Transaction.order_id == o.id,
                        Transaction.txn_ref.like(f"{SWAP_TXN_PREFIX}%"),
                    )
                )
            ).scalars().all()
            modify_payments = sorted(
                [t.type, round(float(t.amount), 2), t.gateway_ref] for t in txns
            )
        exchange = None
        if status == "exchange requested":
            changes = (
                await session.execute(
                    select(OrderItemChange).where(
                        OrderItemChange.order_id == o.id, OrderItemChange.kind == "exchange"
                    )
                )
            ).scalars().all()
            exchange = {
                "items": sorted(c.old_sku for c in changes),
                "new_items": sorted(c.new_sku for c in changes),
                "payment_method_id": changes[0].payment_method_ref if changes else None,
                "price_difference": round(
                    float(sum(c.new_price - c.old_price for c in changes)), 2),
            }
        view[o.order_number] = {
            "status": status,
            "items": sorted(items),
            "address": tau_address(o.shipping_address),
            "modify_payments": modify_payments,
            "return_items": sorted(returned.get(o.order_number, [])),
            "exchange": exchange,
        }
    customer = await session.get(Customer, customer_id) if customer_id != -1 else None
    address = tau_address(customer.default_address) if customer else None
    return view, address, cancel_reasons, writes


def classify_failure(
    exp, got, initial, addresses, term, escalated, esc_reason, nl_ok, infra
) -> str:
    """`addresses` = (expected, got, initial) profile address."""
    addr_exp, addr_got, addr_initial = addresses
    if infra:
        return "infra_error"
    if exp == got and addr_exp == addr_got and nl_ok:
        return "pass"
    if exp == got and addr_exp == addr_got and not nl_ok:
        return "db_ok_nl_assertion_failed"
    if escalated and esc_reason == "turn_budget_exceeded":
        return "hit_turn_budget"
    wrong, missed = 0, 0
    for oid in set(exp) | set(got):
        e, g = exp.get(oid), got.get(oid)
        if e == g:
            continue
        if g == initial.get(oid):
            missed += 1  # the order was left as it was
        else:
            wrong += 1  # changed, but not to what the gold run ends with
    if addr_exp != addr_got:
        if addr_got == addr_initial:
            missed += 1
        else:
            wrong += 1
    if wrong:
        return "wrong_write"
    if escalated:
        return f"escalated_instead_of_acting:{esc_reason}"
    if term not in ("user_stop", "transferred"):
        return f"no_write_conversation_{term}"
    return "missed_write"


# ============================================================================
# one trial
# ============================================================================


async def run_conversation(
    task: dict, trial: int, customer_id: int, uid: str | None, ctx: dict
) -> dict:
    sim: UserSim = ctx["sim"]
    # unique per attempt: a retried trial must never dedupe against its
    # failed first attempt (UNIQUE (channel, external_message_id))
    attempt = uuid.uuid4().hex[:8]
    external_thread_id = f"tau2-{task['id']}-t{trial}-{attempt}"
    sender = f"tau2:{uid}" if uid else f"tau2-anon:{task['id']}:{trial}:{attempt}"
    history: list[tuple[str, str]] = [("agent", ctx["prepared"]["first_agent_message"])]
    transcript = [{"role": "assistant", "content": history[0][1]}]
    termination = "max_turns"
    ticket_ids: set[int] = set()
    run_ids: list[int] = []
    stops = ctx["prepared"]["stop_tokens"]

    for turn in range(ctx["max_user_turns"]):
        user_text = await sim.next_message(task["user_instructions"], history)
        transcript.append({"role": "user", "content": user_text})
        history.append(("user", user_text))
        hit = next((s for s in stops if s in user_text), None)
        if hit:
            termination = {"###STOP###": "user_stop", "###TRANSFER###": "transferred",
                           "###OUT-OF-SCOPE###": "user_out_of_scope"}[hit]
            break

        async with async_session_factory() as session:
            message = await ingest_message(
                session, channel="web", external_thread_id=external_thread_id,
                sender_external_id=sender, text=user_text,
                external_message_id=f"tau2-{task['id']}-{trial}-{turn}-{attempt}",
                raw_payload={"tau2_task": task["id"], "trial": trial, "turn": turn},
            )
            await session.commit()
            if message is None:
                termination = "deduped"
                break
            conversation_id = message.conversation_id
            ticket = (
                await session.execute(
                    select(Ticket).where(Ticket.conversation_id == conversation_id)
                    .order_by(Ticket.created_at.desc()).limit(1)
                )
            ).scalars().first()
            # plain values: a rollback in the retry loop expires ORM objects
            ticket_id, ticket_customer = ticket.id, ticket.customer_id
            message_id = message.id
            latest = message.body_redacted or message.body
            ticket_ids.add(ticket_id)
            if customer_id != -1 and ticket_customer != customer_id:
                raise RuntimeError("identity resolved to an unexpected customer")
            # A free-tier 429 storm should cost time, not the whole trial:
            # retry the same turn (same stored message) after a pause.
            for retry in range(ctx["turn_retries"] + 1):
                try:
                    state = await asyncio.wait_for(
                        run_agent(
                            session, ticket_id=ticket_id, conversation_id=conversation_id,
                            customer_id=ticket_customer, channel="web",
                            external_thread_id=external_thread_id, message_id=message_id,
                            latest_message=latest,
                        ),
                        timeout=ctx["turn_timeout"],
                    )
                    break
                except (AllProvidersFailedError, TimeoutError):
                    await session.rollback()
                    if retry == ctx["turn_retries"]:
                        raise
                    await asyncio.sleep(30 * (retry + 1))
            if isinstance(state, dict) and state.get("run_id"):
                run_ids.append(state["run_id"])
            replies = (
                await session.execute(
                    select(Message.body).where(
                        Message.conversation_id == conversation_id,
                        Message.role == "assistant", Message.id > message_id,
                    ).order_by(Message.id)
                )
            ).scalars().all()
            status_now = (
                await session.execute(select(Ticket.status).where(Ticket.id == ticket_id))
            ).scalar_one()
            escalated = status_now in ("escalated", "human_working")

        reply = "\n\n".join(replies).strip()
        if reply:
            transcript.append({"role": "assistant", "content": reply})
            history.append(("agent", reply))
        if escalated:
            termination = "transferred"
            break
        if not reply:
            termination = "no_reply"
            break

    return {
        "transcript": transcript, "termination": termination,
        "ticket_ids": sorted(ticket_ids), "run_ids": run_ids,
    }


async def run_trial(task: dict, trial: int, ctx: dict) -> dict:
    db = ctx["db"]
    uid = task["user_ids"][0] if task["user_ids"] else None
    start = time.monotonic()
    row = {"task_id": task["id"], "trial": trial, "kind": task["kind"], "scope": task["scope"]}
    lock = ctx["locks"][uid or f"anon-{task['id']}-{trial}"]
    async with lock, ctx["sem"]:
        try:
            if uid is not None:
                customer_id = ctx["customers"][uid]
                async with async_session_factory() as session:
                    await reset_user(session, db, uid, customer_id)
            else:
                customer_id = -1  # fresh, unknown sender: resolved by ingress
            convo = await run_conversation(task, trial, customer_id, uid, ctx)

            async with async_session_factory() as session:
                if customer_id == -1 and convo["ticket_ids"]:
                    customer_id = (
                        await session.execute(
                            select(Ticket.customer_id).where(Ticket.id == convo["ticket_ids"][0])
                        )
                    ).scalar_one()
                got, got_addr, reasons, writes = await final_view(
                    session, db, uid, customer_id, convo["ticket_ids"] or [-1]
                )
                esc = (
                    await session.execute(
                        select(Escalation.reason_code).where(
                            Escalation.ticket_id.in_(convo["ticket_ids"] or [-1])
                        ).order_by(Escalation.created_at.desc()).limit(1)
                    )
                ).scalars().first()
                runs = (
                    await session.execute(
                        select(
                            func.coalesce(func.sum(AgentRun.est_cost_usd), 0),
                            func.coalesce(func.sum(AgentRun.latency_ms), 0),
                            func.coalesce(func.sum(AgentRun.total_tokens_in), 0),
                            func.coalesce(func.sum(AgentRun.total_tokens_out), 0),
                        ).where(AgentRun.id.in_(convo["run_ids"] or [-1]))
                    )
                ).one()
                tool_names = (
                    await session.execute(
                        select(ToolCall.tool_name).where(
                            ToolCall.ticket_id.in_(convo["ticket_ids"] or [-1])
                        )
                    )
                ).scalars().all()
            exp, exp_addr = expected_view(db, task, uid)
            initial = initial_view(db, db["users"][uid]["orders"]) if uid else {}
            addr_initial = address_view(db["users"][uid]["address"]) if uid else None
            db_pass = exp == got and exp_addr == got_addr
            # strict extra: the cancel reason tau2 requires is one of two fixed strings
            gold_reasons = {
                oid: e["cancel_reason"] for oid, e in task["gold_effects"].items()
                if e["cancel_reason"]
            }
            reason_ok = all(reasons.get(o) == r for o, r in gold_reasons.items())
            nl_ok, nl_detail = True, []
            if task["nl_assertions"]:
                for j in range(5):
                    try:
                        nl_ok, nl_detail = await judge_nl(
                            convo["transcript"], task["nl_assertions"])
                        break
                    except AllProvidersFailedError:
                        if j == 4:
                            raise  # becomes an infra_error trial, not a task failure
                        await asyncio.sleep(20 * (j + 1))
            term_ok = convo["termination"] in ("user_stop", "transferred", "user_out_of_scope")
            escalated = convo["termination"] == "transferred" and esc is not None
            reward = 1.0 if (db_pass and nl_ok) else 0.0
            row.update(
                reward=reward, db_pass=db_pass, nl_pass=nl_ok, cancel_reason_exact=reason_ok,
                reward_strict=1.0 if reward and reason_ok else 0.0,
                termination=convo["termination"], terminated_normally=term_ok,
                escalated=escalated, escalation_reason=esc,
                failure=classify_failure(
                    exp, got, initial, (exp_addr, got_addr, addr_initial),
                    convo["termination"], escalated, esc, nl_ok, False),
                expected={"orders": exp, "address": exp_addr} if not db_pass else None,
                got={"orders": got, "address": got_addr} if not db_pass else None,
                writes=writes, tools_called=dict(Counter(tool_names)),
                nl_detail=nl_detail,
                turns=sum(1 for m in convo["transcript"] if m["role"] == "user"),
                est_cost_usd=float(runs[0]), agent_latency_ms=int(runs[1]),
                tokens_in=int(runs[2]), tokens_out=int(runs[3]),
                transcript=convo["transcript"],
            )
        except Exception as exc:  # noqa: BLE001 - one bad trial must not kill the run
            infra = isinstance(exc, AllProvidersFailedError | asyncio.TimeoutError)
            row.update(reward=0.0, error=f"{type(exc).__name__}: {exc}"[:500],
                       failure="infra_error" if infra else "harness_error", infra_error=infra)
            print(f"  [ERROR] task {task['id']} trial {trial}: {row['error']}", file=sys.stderr)
    row["wall_seconds"] = round(time.monotonic() - start, 1)
    return row


# ============================================================================
# summary
# ============================================================================


def pass_hat_k(per_task: dict[str, list[float]], k: int) -> float | None:
    vals = []
    for rewards in per_task.values():
        n, c = len(rewards), int(sum(1 for r in rewards if r >= 1.0))
        if n < k:
            continue
        vals.append(math.comb(c, k) / math.comb(n, k))
    return round(sum(vals) / len(vals), 4) if vals else None


def summarize(rows: list[dict], prepared: dict, key: str = "reward") -> dict:
    tasks = prepared["tasks"]
    in_scope = [t for t in tasks if t["scope"] == "in"]
    ran = [r for r in rows if r["scope"] == "in"]
    per_task: dict[str, list[float]] = defaultdict(list)
    for r in ran:
        per_task[r["task_id"]].append(r.get(key, 0.0))
    max_k = max((len(v) for v in per_task.values()), default=0)
    out: dict = {
        "tasks_total": len(tasks),
        "tasks_in_scope": len(in_scope),
        "coverage": round(len(in_scope) / len(tasks), 4),
        "out_of_scope_reasons": dict(
            Counter(r for t in tasks if t["scope"] == "out" for r in t["out_reasons"])
        ),
        "in_scope_by_kind": dict(Counter(t["kind"] for t in in_scope)),
        "tasks_run": len(per_task),
        "trials_run": len(ran),
        "trials_per_task": max_k,
        "pass_hat": {f"pass^{k}": pass_hat_k(per_task, k) for k in range(1, min(max_k, 4) + 1)},
    }
    if key == "reward":
        infra = [r for r in ran if r.get("infra_error")]
        out["infra_error_trials"] = len(infra)
        clean = defaultdict(list)
        for r in ran:
            if not r.get("infra_error"):
                clean[r["task_id"]].append(r["reward"])
        out["pass_hat_excluding_infra_errors"] = {
            f"pass^{k}": pass_hat_k(clean, k) for k in range(1, min(max_k, 4) + 1)
        }
        by_kind: dict[str, list[float]] = defaultdict(list)
        for r in ran:
            by_kind[r["kind"]].append(r["reward"])
        out["pass1_by_kind"] = {k: round(sum(v) / len(v), 4) for k, v in by_kind.items()}
        out["failure_categories"] = dict(
            Counter(r.get("failure", "?") for r in ran if r.get("reward", 0) < 1.0)
        )
        out["db_pass_rate"] = round(
            sum(1 for r in ran if r.get("db_pass")) / max(len(ran), 1), 4)
        out["nl_pass_rate"] = round(
            sum(1 for r in ran if r.get("nl_pass")) / max(len(ran), 1), 4)
        out["escalated_rate"] = round(
            sum(1 for r in ran if r.get("escalated")) / max(len(ran), 1), 4)
        out["cost_usd_total"] = round(sum(r.get("est_cost_usd", 0.0) for r in ran), 4)
        out["mean_turns"] = round(sum(r.get("turns", 0) for r in ran) / max(len(ran), 1), 2)
        # also report the all-114 view, counting out-of-scope tasks as failures
        n_all = len(tasks)
        pass1_in = out["pass_hat"].get("pass^1") or 0.0
        out["pass1_if_out_of_scope_counted_as_fail"] = round(
            pass1_in * len(in_scope) / n_all, 4)
    return out


def failure_examples(rows: list[dict], limit: int = 3) -> dict:
    ex: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        if r.get("reward", 0) >= 1.0 or r["scope"] != "in":
            continue
        cat = (r.get("failure") or "?").split(":")[0]
        if len(ex[cat]) < limit:
            ex[cat].append({
                "task": r["task_id"], "trial": r["trial"], "kind": r["kind"],
                "termination": r.get("termination"), "expected": r.get("expected"),
                "got": r.get("got"), "error": r.get("error"),
            })
    return dict(ex)


# ============================================================================
# main
# ============================================================================


async def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tau2-dir", default="/tmp/tau2/src")
    p.add_argument("--prepared", default=str(HERE / "prepared_tasks.json"))
    p.add_argument("--tasks", default=None, help="comma-separated task ids")
    p.add_argument("--scope", choices=["in", "all"], default="in")
    p.add_argument("--trials", type=int, default=1)
    p.add_argument("--concurrency", type=int, default=4)
    p.add_argument("--limit", type=int, default=None)
    p.add_argument("--tag", default=None)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--load-only", action="store_true")
    p.add_argument("--reload", action="store_true", help="wipe the tau2 database and reload")
    p.add_argument("--report-only", action="store_true")
    p.add_argument("--no-policy-kb", action="store_true")
    p.add_argument("--max-ai-turns", type=int, default=60)
    p.add_argument("--max-user-turns", type=int, default=30)
    p.add_argument("--turn-timeout", type=int, default=420)
    p.add_argument("--user-route", default=DEFAULT_USER_ROUTE)
    p.add_argument("--llm-retries", type=int, default=8)
    p.add_argument("--turn-retries", type=int, default=4)
    p.add_argument("--infra-retries", type=int, default=2)
    args = p.parse_args()

    prepared = json.loads(Path(args.prepared).read_text())
    tag = args.tag or datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    REPORTS_DIR.mkdir(exist_ok=True)
    rows_path = REPORTS_DIR / f"tau2-{tag}.jsonl"
    summary_path = REPORTS_DIR / f"tau2-{tag}.summary.json"

    if args.report_only:
        rows = [json.loads(line) for line in rows_path.read_text().splitlines() if line]
        _write_summary(rows, prepared, summary_path, {})
        return

    db = json.loads((Path(args.tau2_dir) / "data/tau2/domains/retail/db.json").read_text())

    await get_checkpointer()  # create checkpoint tables before any run (see workers/settings.py)
    customers = await load_retail(db, reload=args.reload)
    chunks = await load_policy_kb(prepared["policy_md"], enabled=not args.no_policy_kb)
    print(f"tau2 db ready: {len(customers)} users, policy KB chunks: {chunks}")
    if args.load_only:
        await close_checkpointer()
        await engine.dispose()
        return

    patch_llm_retries(args.llm_retries)
    settings.max_ai_turns = args.max_ai_turns
    settings.llm_cache_enabled = False  # trials must be independent samples

    tasks = prepared["tasks"]
    if args.scope == "in":
        tasks = [t for t in tasks if t["scope"] == "in"]
    if args.tasks:
        wanted = set(args.tasks.split(","))
        tasks = [t for t in tasks if t["id"] in wanted]
    if args.limit:
        tasks = tasks[: args.limit]

    done: set[tuple[str, int]] = set()
    rows: list[dict] = []
    if args.resume and rows_path.exists():
        rows = [json.loads(line) for line in rows_path.read_text().splitlines() if line]
        # infra errors are re-run on resume
        rows = [r for r in rows if not r.get("infra_error") and "harness_error" != r.get("failure")]
        done = {(r["task_id"], r["trial"]) for r in rows}
        rows_path.write_text("".join(json.dumps(r, default=str) + "\n" for r in rows))

    ctx = {
        "db": db, "customers": customers, "prepared": prepared,
        "sim": UserSim(prepared["user_prompt_prefix"], prepared["user_prompt_suffix"],
                       args.user_route),
        "sem": asyncio.Semaphore(args.concurrency),
        "locks": defaultdict(asyncio.Lock),
        "max_user_turns": args.max_user_turns, "turn_timeout": args.turn_timeout,
        "turn_retries": args.turn_retries,
    }
    meta = {
        "tag": tag, "started_at": datetime.now(UTC).isoformat(),
        "agent_models": {
            "llm_provider": settings.llm_provider, "model_reason": settings.model_reason,
            "route_reason": settings.route_reason, "route_specialist": settings.route_specialist,
            "route_verify": settings.route_verify, "route_classify": settings.route_classify,
            "route_summarize": settings.route_summarize,
            "classify_engine": settings.classify_engine, "judge": settings.judge_model,
        },
        "user_simulator_route": args.user_route, "policy_kb": not args.no_policy_kb,
        "max_ai_turns": settings.max_ai_turns, "max_tool_calls": settings.max_tool_calls,
        "trials": args.trials, "concurrency": args.concurrency, "scope": args.scope,
    }
    print(json.dumps(meta, indent=1))

    jobs = [(t, i) for i in range(args.trials) for t in tasks if (t["id"], i) not in done]
    # trial 0 of every task first, then trial 1, ...: a run cut short still
    # has a complete pass^1 (shuffled inside each trial round)
    random.Random(7).shuffle(jobs)
    jobs.sort(key=lambda j: j[1])
    print(f"{len(jobs)} trials to run ({len(tasks)} tasks x {args.trials})")
    write_lock = asyncio.Lock()
    t0 = time.monotonic()

    async def one(task: dict, trial: int) -> None:
        row = None
        for attempt in range(args.infra_retries + 1):
            row = await run_trial(task, trial, ctx)
            if not row.get("infra_error"):
                break
            await asyncio.sleep(20 * (attempt + 1))
        row["attempts"] = attempt + 1
        async with write_lock:
            rows.append(row)
            with rows_path.open("a") as f:
                f.write(json.dumps(row, default=str) + "\n")
            print(
                f"  [{'PASS' if row['reward'] >= 1 else 'FAIL'}] task {row['task_id']} "
                f"t{trial} {row.get('failure', '')} ({row['wall_seconds']}s) "
                f"{len(rows)}/{len(jobs) + len(done)}",
                flush=True,
            )

    await asyncio.gather(*(one(t, i) for t, i in jobs))
    meta["finished_at"] = datetime.now(UTC).isoformat()
    meta["wall_seconds"] = round(time.monotonic() - t0, 1)
    _write_summary(rows, prepared, summary_path, meta)
    await close_checkpointer()
    await engine.dispose()


def _write_summary(rows: list[dict], prepared: dict, path: Path, meta: dict) -> None:
    summary = {
        "meta": meta,
        "lenient_cancel_reason": summarize(rows, prepared, "reward"),
        "strict_cancel_reason": summarize(rows, prepared, "reward_strict"),
        "failure_examples": failure_examples(rows),
    }
    path.write_text(json.dumps(summary, indent=1, default=str))
    print(json.dumps({k: v for k, v in summary.items() if k != "failure_examples"},
                     indent=1, default=str))
    print(f"wrote {path}")


if __name__ == "__main__":
    asyncio.run(main())
