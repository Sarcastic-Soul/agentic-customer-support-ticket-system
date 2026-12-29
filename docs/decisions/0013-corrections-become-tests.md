# 0013 - A corrected reply becomes a test

Date: 2026-12-29

## Context

Staff see the AI's mistakes first, but nothing they noticed ever reached the
eval. The same mistake could come back after any prompt or model change.

## Decision

Staff can mark any AI reply as wrong and say what a right one must, or must
not, say. That is saved in `corrections` as a ready-to-run eval case, built
from the customer's messages up to that reply.

- **Redacted text only.** A case ends up in a file and outlives the ticket.
- **The wrong reply has to fail the new case.** If it would pass, saving is
  refused, because that case would not test anything.
- **Exported by hand** (`make corrections`), then run with
  `make eval ARGS="--dataset corrections"`. Someone looks before it joins the
  main set.

## Why not feed corrections straight into the prompt

It would change the agent's behaviour with no check on what else it broke. A
failing test shows the problem and proves the fix, whatever the fix is.

## Consequences

- Checks are plain text matches, so short facts work best ("7 days", not a
  full sentence).
- A case for a real customer needs that customer in the database it runs on.
