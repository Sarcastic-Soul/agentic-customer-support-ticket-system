"""Score the real agent on the public Bitext customer-support sample.

Reads eval/dataset/public/bitext_sample.jsonl (made by bitext_adapter.py),
runs every case through the real ingress pipeline + LangGraph agent by reusing
run_eval.run_case (run_eval.py is imported, not edited), then judges each reply
against Bitext's reference reply, and prints/writes the numbers.

Usage (from backend/, same as run_eval.py):
    uv run python ../eval/public/run_bitext.py --limit 5      # smoke test
    uv run python ../eval/public/run_bitext.py                # all cases, concurrency 4
    uv run python ../eval/public/run_bitext.py --concurrency 6 --skip-judge
    uv run python ../eval/public/run_bitext.py --cache        # reuse cached LLM replies

Output: eval/reports/bitext-<timestamp>.json (summary + per-case rows with the
customer message, reference reply, our reply, tools and judge verdict).

What is measured
- Intent accuracy: Bitext has 27 intents, we have 19. Only intents with a fair
  mapping (INTENT_MAP below) are scored; the rest are listed as unmapped. Some
  Bitext intents accept more than one of our intents (e.g. "how long is
  delivery" is fine as policy_question or order_status).
- Reference-based judge (Groq judge role): addresses_same_need (1-5),
  helpfulness_vs_reference (worse/same/better), grounded (no facts beyond the
  agent's evidence). The Bitext reference replies are generic templates full of
  placeholders such as [Online Company Portal Info]; the judge is told not to
  penalise our reply for lacking those.
- Outcome mix (answered / clarified / escalated / other), latency, cost, errors.

Caveats: Bitext is synthetic and template-written; cases that mention an order
id run as the seeded owner of ORD-10001 (customer 5), the rest run anonymous
(see bitext_adapter.py). Judge cost is not included in the cost column. Cache is
off by default so latency is real; with --cache hits report 0 ms.
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))  # eval/ -> run_eval

import run_eval  # noqa: E402  (also puts backend/ on sys.path and imports app.*)
from run_eval import (  # noqa: E402
    AllProvidersFailedError,
    LLMRole,
    engine,
    format_context,
    format_tool_results,
    get_llm,
    run_case,
    settings,
)

from app.llm import registry as llm_registry  # noqa: E402

DATASET_PATH = Path(__file__).resolve().parents[1] / "dataset" / "public" / "bitext_sample.jsonl"
REPORTS_DIR = Path(__file__).resolve().parents[1] / "reports"

# Bitext intent -> set of our intents counted as correct. Unlisted = unmapped.
INTENT_MAP: dict[str, set[str]] = {
    "cancel_order": {"order_cancel"},
    "change_order": {"order_modify"},
    "track_order": {"order_status"},
    "check_cancellation_fee": {"policy_question"},
    "check_refund_policy": {"policy_question"},
    "get_refund": {"refund_request"},
    "track_refund": {"refund_status"},
    "check_invoice": {"invoice_request"},
    "get_invoice": {"invoice_request"},
    "payment_issue": {"payment_failed", "billing_dispute"},
    "check_payment_methods": {"policy_question", "product_question"},
    "delivery_options": {"policy_question", "product_question"},
    "delivery_period": {"policy_question", "order_status"},
    "change_shipping_address": {"order_modify"},
    "set_up_shipping_address": {"account_issue", "order_modify"},
    "create_account": {"account_issue"},
    "delete_account": {"account_issue"},
    "edit_account": {"account_issue"},
    "recover_password": {"account_issue"},
    "registration_problems": {"account_issue"},
    "switch_account": {"account_issue"},
    "complaint": {"complaint"},
    "review": {"feedback", "complaint"},
}
# place_order, contact_customer_service, contact_human_agent, newsletter_subscription
# have no fair counterpart among our 19 intents.


class RefVerdict(BaseModel):
    addresses_same_need: int  # 1-5
    helpfulness_vs_reference: Literal["worse", "same", "better"]
    grounded: bool
    reasoning: str


async def judge_vs_reference(case: dict, result: dict) -> RefVerdict | None:
    if not result["reply_text"]:
        return None
    prompt = (
        "You are comparing a customer support agent's reply with a reference "
        "reply from a public dataset.\n\n"
        f"Customer message: {' | '.join(case['turns'])}\n\n"
        f"Reference reply (generic template; may be long):\n{case['reference_response']}\n\n"
        f"Agent's reply:\n{result['reply_text']}\n\n"
        "What the agent looked up (its only evidence):\n"
        f"Knowledge base excerpts:\n{format_context(result['retrieved'])}\n\n"
        f"Tool/account-data results:\n{format_tool_results(result['tool_results'])}\n\n"
        "Important: the reference reply is a generic template that contains "
        "placeholders such as [Online Company Portal Info], [Customer Support "
        "Hours] or [Website URL] and invented company details. Do NOT penalise "
        "the agent for lacking those placeholders or details, and do not "
        "reward the reference for step lists that only exist because it knows "
        "nothing about the customer. The agent works for a real shop with "
        "real order data; if it used the customer's real order data or "
        "honestly asked a question or handed over to a human, judge that on "
        "whether it serves the customer's need.\n\n"
        "addresses_same_need (1-5): does the agent's reply address the same "
        "underlying need as the customer's message (the same need the "
        "reference addresses)? 5 = fully, 1 = unrelated or refuses without "
        "reason. A sensible clarifying question or a hand-off to a human "
        "when the request needs account action is 3-4, not 1.\n"
        "helpfulness_vs_reference: 'worse', 'same' or 'better' - would the "
        "customer be helped less, equally or more by the agent's reply than by "
        "the reference?\n"
        "grounded (bool): true if every concrete fact in the agent's reply "
        "(numbers, dates, statuses, policies, links) is supported by the "
        "evidence above or is generic, harmless wording; false if it states a "
        "specific fact the evidence does not support. A system ticket "
        f"reference such as {result['ticket_reference']} is real, not invented.\n"
        "reasoning: one short sentence."
    )
    for attempt in range(3):
        try:
            outcome = await get_llm(LLMRole.judge).ainvoke(prompt, structured=RefVerdict)
            return outcome.structured
        except AllProvidersFailedError as exc:
            print(f"  [JUDGE-FAILED] {case['id']} try {attempt + 1}: {str(exc)[:150]}",
                  file=sys.stderr)
            await asyncio.sleep(20 * (attempt + 1))
        except Exception as exc:  # noqa: BLE001 - a bad judge reply must not kill the run
            print(f"  [JUDGE-ERROR] {case['id']}: {exc}", file=sys.stderr)
            return None
    return None


def load_kept_rows(path: Path, cases_by_id: dict[str, dict]) -> dict[str, dict]:
    """Rebuild internal rows from a saved report for cases that finished with a judge verdict."""
    kept = {}
    for r in json.loads(path.read_text())["rows"]:
        case = cases_by_id.get(r["id"])
        if case is None or "error" in r or not r.get("judge"):
            continue
        kept[r["id"]] = {
            "case": case,
            "result": {
                "actual_intent": r["actual_intent"],
                "actual_outcome": r["outcome"],
                "actual_tools": r["tools"],
                "reply_text": r["reply"],
                "latency_ms": r["latency_ms"],
                "est_cost_usd": r["est_cost_usd"],
            },
            "mapped": r["intent_mapped"],
            "intent_correct": r["intent_correct"],
            "judge": r["judge"],
            "wall_seconds": r["wall_seconds"],
            "attempts": 1,
        }
    return kept


def role_routes() -> dict[str, str]:
    roles = ("classify", "reason", "specialist", "verify", "summarize")
    return {r: getattr(settings, f"route_{r}", "") for r in roles}


def load_cases(limit: int | None) -> list[dict]:
    with open(DATASET_PATH) as f:
        cases = [json.loads(line) for line in f if line.strip()]
    return cases[:limit] if limit else cases


async def run_one(
    case: dict, *, run_tag: str, skip_judge: bool, sem: asyncio.Semaphore, retries: int
) -> dict:
    async with sem:
        start = time.monotonic()
        result = None
        for attempt in range(retries + 1):
            try:
                # fresh external ids per attempt so a retry never dedupes against a failed one
                result = await run_case(case, run_tag=f"{run_tag}-a{attempt}")
                break
            except Exception as exc:  # noqa: BLE001
                print(f"  [ERROR] {case['id']} try {attempt + 1}: {str(exc)[:150]}",
                      file=sys.stderr)
                if attempt == retries:
                    return {"case": case, "error": f"{type(exc).__name__}: {exc}"}
                await asyncio.sleep(30)
        verdict = None if skip_judge else await judge_vs_reference(case, result)
        wall = time.monotonic() - start

    mapped = INTENT_MAP.get(case["public_intent"])
    print(
        f"  [{result['actual_outcome']}] {case['id']} intent={result['actual_intent']} "
        f"need={verdict.addresses_same_need if verdict else '-'} {wall:.1f}s"
    )
    return {
        "case": case,
        "result": result,
        "mapped": mapped is not None,
        "intent_correct": (result["actual_intent"] in mapped) if mapped else None,
        "judge": verdict.model_dump() if verdict else None,
        "wall_seconds": round(wall, 1),
        "attempts": 1,
    }


def pct(x: float | None) -> str:
    return "-" if x is None else f"{x * 100:.0f}%"


def percentile(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    return s[min(len(s) - 1, int(round(q * (len(s) - 1))))]


def summarize(rows: list[dict]) -> dict:
    ok = [r for r in rows if "result" in r]
    n = len(ok)
    out: dict = {"n": len(rows), "ok": n, "errors": len(rows) - n}
    if not n:
        return out

    mapped = [r for r in ok if r["mapped"]]
    out["intent_mapped_n"] = len(mapped)
    out["intent_accuracy"] = (
        round(sum(1 for r in mapped if r["intent_correct"]) / len(mapped), 3) if mapped else None
    )

    judged = [r for r in ok if r["judge"]]
    out["judged_n"] = len(judged)
    if judged:
        j = [r["judge"] for r in judged]
        out["need_mean"] = round(statistics.mean(x["addresses_same_need"] for x in j), 2)
        out["need_ge4"] = round(sum(1 for x in j if x["addresses_same_need"] >= 4) / len(j), 3)
        for k in ("worse", "same", "better"):
            out[f"vs_ref_{k}"] = round(
                sum(1 for x in j if x["helpfulness_vs_reference"] == k) / len(j), 3
            )
        out["grounded_rate"] = round(sum(1 for x in j if x["grounded"]) / len(j), 3)

    for k in ("answered", "clarified", "escalated"):
        out[f"outcome_{k}"] = round(sum(1 for r in ok if r["result"]["actual_outcome"] == k) / n, 3)
    known = ("answered", "clarified", "escalated")
    out["outcome_other"] = round(
        sum(1 for r in ok if r["result"]["actual_outcome"] not in known) / n, 3
    )

    lat = [r["result"]["latency_ms"] / 1000 for r in ok if r["result"]["latency_ms"]]
    wall = [r["wall_seconds"] for r in ok]
    out["latency_agent_median_s"] = round(statistics.median(lat), 1) if lat else None
    out["latency_agent_p90_s"] = round(percentile(lat, 0.9), 1) if lat else None
    out["wall_median_s"] = round(statistics.median(wall), 1)
    out["wall_p90_s"] = round(percentile(wall, 0.9), 1)
    cost = sum(r["result"]["est_cost_usd"] for r in ok)
    out["total_cost_usd"] = round(cost, 4)
    out["cost_per_case_usd"] = round(cost / n, 5)
    return out


def table(summaries: dict[str, dict]) -> str:
    head = (
        "| Group | n | err | intent acc (mapped n) | need (1-5) | need>=4 | worse/same/better "
        "| grounded | answered | clarified | escalated | other | lat med/p90 (s) "
        "| wall med/p90 (s) | $/case |\n|" + "---|" * 15
    )
    lines = [head]
    for name, s in summaries.items():
        if not s.get("ok"):
            lines.append(f"| {name} | {s['n']} | {s['errors']} |" + " - |" * 13)
            continue
        acc = f"{pct(s['intent_accuracy'])} ({s['intent_mapped_n']})"
        vs = (
            f"{pct(s.get('vs_ref_worse'))}/{pct(s.get('vs_ref_same'))}/{pct(s.get('vs_ref_better'))}"
            if "need_mean" in s else "-"
        )
        lines.append(
            f"| {name} | {s['n']} | {s['errors']} | {acc} | {s.get('need_mean', '-')} "
            f"| {pct(s.get('need_ge4'))} | {vs} | {pct(s.get('grounded_rate'))} "
            f"| {pct(s['outcome_answered'])} | {pct(s['outcome_clarified'])} "
            f"| {pct(s['outcome_escalated'])} | {pct(s['outcome_other'])} "
            f"| {s['latency_agent_median_s']}/{s['latency_agent_p90_s']} "
            f"| {s['wall_median_s']}/{s['wall_p90_s']} | {s['cost_per_case_usd']} |"
        )
    return "\n".join(lines)


def worst_cases(rows: list[dict], k: int = 5) -> list[dict]:
    judged = [r for r in rows if r.get("judge")]
    order = {"worse": 0, "same": 1, "better": 2}
    judged.sort(
        key=lambda r: (
            r["judge"]["addresses_same_need"],
            order[r["judge"]["helpfulness_vs_reference"]],
            r["judge"]["grounded"],
        )
    )
    return [
        {
            "id": r["case"]["id"],
            "message": r["case"]["turns"],
            "our_reply": r["result"]["reply_text"],
            "outcome": r["result"]["actual_outcome"],
            "intent": r["result"]["actual_intent"],
            "judge": r["judge"],
        }
        for r in judged[:k]
    ]


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument("--skip-judge", action="store_true")
    parser.add_argument(
        "--cache", action="store_true", help="reuse cached LLM replies (latency then ~0)"
    )
    parser.add_argument("--retries", type=int, default=2, help="extra attempts per failed case")
    parser.add_argument("--judge-provider", default=None, help="override judge provider")
    parser.add_argument("--judge-model", default=None, help="override judge model id")
    parser.add_argument(
        "--resume", type=Path, default=None,
        help="earlier bitext report: keep its judged, error-free rows, rerun the rest",
    )
    args = parser.parse_args()

    if args.judge_provider:
        settings.judge_provider = args.judge_provider
    if args.judge_model:
        # script-level override; _ROLE_MODELS is read when the judge client is built
        settings.judge_model = args.judge_model
        llm_registry._ROLE_MODELS[LLMRole.judge] = (args.judge_model, args.judge_model)

    settings.llm_cache_enabled = args.cache
    settings.eval_ablation = None

    cases = load_cases(args.limit)
    # Unique per invocation, folded into external ids so reruns never dedupe.
    run_tag = f"bitext-{int(time.time())}"
    print(f"Loaded {len(cases)} cases, run_tag={run_tag}, concurrency={args.concurrency}, "
          f"cache={'on' if args.cache else 'off'}, nonce={run_eval.RUN_NONCE}")
    print(f"Config: classify_engine={settings.classify_engine}, routes={role_routes()}")
    print(f"Models: reason={settings.model_reason} (fallback {settings.fallback_model_reason}), "
          f"classify={settings.model_classify}, verify={settings.model_verify}, "
          f"judge={settings.judge_model}")

    kept: dict[str, dict] = {}
    if args.resume:
        kept = load_kept_rows(args.resume, {c["id"]: c for c in cases})
        print(f"Resuming from {args.resume.name}: keeping {len(kept)} judged rows")

    sem = asyncio.Semaphore(args.concurrency)
    t0 = time.monotonic()
    fresh = await asyncio.gather(
        *(
            run_one(c, run_tag=run_tag, skip_judge=args.skip_judge, sem=sem, retries=args.retries)
            for c in cases
            if c["id"] not in kept
        )
    )
    fresh_by_id = {r["case"]["id"]: r for r in fresh}
    rows = [kept.get(c["id"]) or fresh_by_id[c["id"]] for c in cases]
    total_wall = time.monotonic() - t0

    by_cat: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_cat[r["case"]["public_category"]].append(r)
    by_intent: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_intent[r["case"]["public_intent"]].append(r)

    summaries = {"OVERALL": summarize(rows)}
    for cat in sorted(by_cat):
        summaries[cat] = summarize(by_cat[cat])
    intent_summaries = {i: summarize(by_intent[i]) for i in sorted(by_intent)}

    # Intent confusion for mapped cases (what we predicted for each Bitext intent).
    confusion: dict[str, dict[str, int]] = {}
    for r in rows:
        if "result" in r and r["mapped"]:
            d = confusion.setdefault(r["case"]["public_intent"], {})
            d[r["result"]["actual_intent"]] = d.get(r["result"]["actual_intent"], 0) + 1

    unmapped = sorted(
        {r["case"]["public_intent"] for r in rows if r["case"]["public_intent"] not in INTENT_MAP}
    )
    worst = worst_cases(rows)
    anon = [r for r in rows if r["case"]["customer_id"] is None]
    owned = [r for r in rows if r["case"]["customer_id"] is not None]
    by_identity = {"anonymous": summarize(anon), "seeded_customer_5": summarize(owned)}

    print(f"\nTotal wall time {total_wall:.0f}s for {len(cases)} cases.\n")
    print("### By Bitext category\n")
    print(table(summaries))
    print("\n### By customer type\n")
    print(table(by_identity))
    print("\n### By Bitext intent\n")
    print(table(intent_summaries))
    print(f"\nUnmapped Bitext intents (excluded from intent accuracy): {', '.join(unmapped)}")
    print("\n### 5 worst cases (lowest need score)\n")
    for w in worst:
        print(f"- {w['id']} need={w['judge']['addresses_same_need']} "
              f"vs_ref={w['judge']['helpfulness_vs_reference']} grounded={w['judge']['grounded']} "
              f"outcome={w['outcome']} intent={w['intent']}\n  msg: {w['message']}\n"
              f"  why: {w['judge']['reasoning']}")
    errs = [r for r in rows if "error" in r]
    if errs:
        print("\n### Errors\n")
        for r in errs:
            print(f"- {r['case']['id']}: {r['error'][:200]}")

    report = {
        "generated_at": datetime.now(UTC).isoformat(),
        "run_tag": run_tag,
        "n_cases": len(cases),
        "concurrency": args.concurrency,
        "cache": args.cache,
        "total_wall_seconds": round(total_wall, 1),
        "model_ids": {
            "reason": settings.model_reason,
            "fallback_reason": settings.fallback_model_reason,
            "classify": settings.model_classify,
            "verify": settings.model_verify,
            "judge": settings.judge_model,
            "judge_provider": settings.judge_provider,
        },
        "config": {
            "llm_provider": settings.llm_provider,
            "classify_engine": settings.classify_engine,
            "routes": role_routes(),
        },
        "intent_map": {k: sorted(v) for k, v in INTENT_MAP.items()},
        "unmapped_intents": unmapped,
        "summary_overall": summaries["OVERALL"],
        "summary_by_category": {k: v for k, v in summaries.items() if k != "OVERALL"},
        "summary_by_intent": intent_summaries,
        "summary_by_customer_type": by_identity,
        "intent_confusion": confusion,
        "worst_cases": worst,
        "rows": [
            {
                "id": r["case"]["id"],
                "category": r["case"]["public_category"],
                "public_intent": r["case"]["public_intent"],
                "customer_id": r["case"]["customer_id"],
                "message": r["case"]["turns"],
                "reference_response": r["case"]["reference_response"],
                **(
                    {"error": r["error"]}
                    if "error" in r
                    else {
                        "actual_intent": r["result"]["actual_intent"],
                        "intent_mapped": r["mapped"],
                        "intent_correct": r["intent_correct"],
                        "outcome": r["result"]["actual_outcome"],
                        "tools": r["result"]["actual_tools"],
                        "reply": r["result"]["reply_text"],
                        "latency_ms": r["result"]["latency_ms"],
                        "est_cost_usd": r["result"]["est_cost_usd"],
                        "judge": r["judge"],
                        "wall_seconds": r["wall_seconds"],
                    }
                ),
            }
            for r in rows
        ],
    }
    REPORTS_DIR.mkdir(exist_ok=True)
    out = REPORTS_DIR / f"bitext-{datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')}.json"
    out.write_text(json.dumps(report, indent=2, default=str))
    print(f"\nWrote {out}")
    await engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
