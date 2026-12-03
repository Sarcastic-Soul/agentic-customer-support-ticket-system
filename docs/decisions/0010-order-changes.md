# 0010 — Item swaps, exchanges and address changes

**Date:** 2026-12-03 · **Status:** accepted · **Extends:** 0006 (specialist agents)

## Context

The agent could cancel, return and refund, but "can I get this in a size L",
"swap it for the black one" and "send it to my office instead" all went to a
person. τ²-bench retail showed the size of the gap: 70 of its 114 tasks need
one of these, so only 44 could be scored.

## Decision

- **Four new write tools** in `backend/app/tools/changes.py`, owned by the
  orders specialist: `modify_order_items` (before shipping),
  `exchange_order_items` (after delivery), `change_order_address`,
  `change_default_address`. One read tool, `get_change_options`, returns in a
  single call everything the specialist needs (what can change and why not,
  sibling variants with price differences, payment methods on file), because
  the whole message has only 5 tool calls.
- **Eligibility is data, as for cancel and return** (non-negotiable 4):
  `orders.modifiable_until`, `orders.items_modified_at` (one item change per
  order), `product_variants.available`, the return window and
  `order_items.returnable`. Checks are `authorize_*` functions in
  `policy/authorize.py`, run inside the tool wrapper.
- **Swaps only within one product** (`product_variants.product_code`): a size
  or colour change, not a different product. A different product is a return
  plus a new order.
- **Price differences settle on a payment method on file.** A gift card must
  cover a charge; a refund over the ceiling is refused, not queued.
- **Reconcile rules:** cancel beats any change on the same order; a carrier
  investigation beats an exchange; swap + address, swap + refund and
  address + refund are independent and both commit. Every other pair still
  escalates as `agent_conflict`.
- **Profile address changes need a verified customer.** It has no intent of
  its own; `account_issue` now also routes to the orders specialist.

## Consequences

- τ²-bench retail coverage goes from 44 to 113 of 114 tasks. The last one
  needs changing an order's payment method, which is not built.
- Every eval case that writes uses its own seeded order, and `make seed` must
  run before an eval. `scripts/overnight_eval.sh` reseeds before each run.
- A price-difference refund is a `refund_initiated` transaction, not a
  `refunds` row, so `get_refund_status` does not show it.
- Presidio tagged "Suite" and street names as people, which broke addresses.
  `core/pii.py` now keeps those, and `authorize_address` refuses any address
  that still holds a `[REDACTED` placeholder.
