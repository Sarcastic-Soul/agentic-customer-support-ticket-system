"""Turn the public Bitext customer-support dataset into eval cases.

Source: huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset
(license cdla-sharing-1.0; synthetic data, 27 intents, ~26.9k rows).

Download the parquet once, then convert a stratified sample (N rows per intent,
fixed seed so reruns use the same cases):

    curl -sSL -o /tmp/bitext.parquet \
      "https://huggingface.co/datasets/bitext/Bitext-customer-support-llm-chatbot-training-dataset/resolve/refs%2Fconvert%2Fparquet/default/train/0000.parquet"
    uv run --with pyarrow python eval/public/bitext_adapter.py /tmp/bitext.parquet --per-intent 5

Output: eval/dataset/public/bitext_sample.jsonl, one case per line. Fields match
eval/dataset/tickets.jsonl where they can, plus `reference_response` (the
dataset's expected reply) for reference-based judging. Bitext has no real
order data, so `{{...}}` placeholders are filled with fixed demo values.

Customer choice: the seeded data (backend/app/seed/data.py, `make seed`) gives
ORD-10001 to customer_id=5 (Ananya Gupta, standard tier, web identity
ananya.gupta@example.com; order is in_transit, INR 1899, not cancellable, no
return window). Any case whose text mentions a filled order/invoice/refund id
(ORD-/INV-/RFD-) is therefore run as customer 5, so order lookups can succeed.
Cases with no such id stay anonymous (customer_id null -> fresh unverified
identity), which is right for pure policy/account/how-to questions. Note that
INV-10001 and RFD-10001 do not exist as ids in our data (invoices are per
order, refunds are numeric rows); the agent has to work from the customer's
orders instead. Run with --retrofit to apply this rule to an existing jsonl in
place (no parquet needed).
"""

import argparse
import json
import random
import re
from collections import defaultdict
from pathlib import Path

OUT_PATH = Path(__file__).resolve().parents[1] / "dataset" / "public" / "bitext_sample.jsonl"

# Bitext placeholders -> values our seeded data can plausibly answer.
PLACEHOLDERS = {
    "order number": "ORD-10001",
    "invoice number": "INV-10001",
    "refund number": "RFD-10001",
    "account": "my account",
    "shipping address": "12 Park Street",
    "payment method": "credit card",
}
PLACEHOLDER_RE = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")

# Owner of ORD-10001 in the seeded data (see module docstring).
ORDER_OWNER_CUSTOMER_ID = 5
ID_MENTION_RE = re.compile(r"\b(?:ORD|INV|RFD)-\d+\b")


def owner_for(turns: list[str]) -> int | None:
    return ORDER_OWNER_CUSTOMER_ID if any(ID_MENTION_RE.search(t) for t in turns) else None


def fill_placeholders(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        key = match.group(1).strip().lower()
        return PLACEHOLDERS.get(key, "[" + match.group(1).strip() + "]")

    return PLACEHOLDER_RE.sub(repl, text)


def convert(rows: list[dict], per_intent: int, seed: int) -> list[dict]:
    by_intent: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        by_intent[row["intent"]].append(row)

    rng = random.Random(seed)
    cases = []
    for intent in sorted(by_intent):
        pool = by_intent[intent]
        for idx, row in enumerate(rng.sample(pool, min(per_intent, len(pool)))):
            cases.append(
                {
                    "id": f"bitext-{intent}-{idx}",
                    "bucket": "public-bitext",
                    "channel": "web",
                    "customer_id": owner_for([fill_placeholders(row["instruction"])]),
                    "turns": [fill_placeholders(row["instruction"])],
                    "public_intent": intent,
                    "public_category": row["category"],
                    "reference_response": fill_placeholders(row["response"]),
                    # Not scored yet: no expected tools or outcome in this dataset.
                    "expected_outcome": None,
                    "expected_tools": [],
                    "must_mention": [],
                    "must_not_mention": [],
                }
            )
    return cases


def retrofit(path: Path) -> None:
    cases = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
    for case in cases:
        case["customer_id"] = owner_for(case["turns"])
    path.write_text("".join(json.dumps(c) + "\n" for c in cases))
    owned = sum(1 for c in cases if c["customer_id"] is not None)
    print(f"retrofitted {len(cases)} cases ({owned} owned by customer {ORDER_OWNER_CUSTOMER_ID})")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("parquet", type=Path, nargs="?")
    parser.add_argument("--retrofit", action="store_true", help="only set customer_id in --out")
    parser.add_argument("--per-intent", type=int, default=5)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--out", type=Path, default=OUT_PATH)
    args = parser.parse_args()

    if args.retrofit:
        retrofit(args.out)
        return
    if args.parquet is None:
        parser.error("parquet path required unless --retrofit")

    import pyarrow.parquet as pq

    rows = pq.read_table(args.parquet).to_pylist()
    cases = convert(rows, args.per_intent, args.seed)

    args.out.parent.mkdir(parents=True, exist_ok=True)
    with open(args.out, "w") as f:
        for case in cases:
            f.write(json.dumps(case) + "\n")
    print(f"wrote {len(cases)} cases from {len(rows)} rows -> {args.out}")


if __name__ == "__main__":
    main()
