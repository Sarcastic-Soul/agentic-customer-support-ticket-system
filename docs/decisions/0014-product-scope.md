# 0014 - What this product covers, and what it does not

Date: 2026-12-29 · Replaces 0003

## Context

This started as a class prototype, and 0003 said which rough edges were fine.
It is now meant to be shown as a product: something a small online shop could
picture using. The bar for "fine" moved.

## Decision

**Must hold, whatever else changes:**

- A customer only ever sees their own data.
- Money and orders change only when code allows it, never because a model said
  so.
- No message is lost, answered twice, or answered by two runs at once.
- Someone in danger, or asking for a person, reaches a person.
- Every number in the docs comes from a saved run that can be repeated.

**Runs on one machine.** One command starts it. It is shown locally and by
video, not hosted.

**Left out, on purpose:**

- One-time codes for customer login. Until then, login without proof only works
  with `ENV=dev`.
- More than one shop, scaling out, and high availability. One shop on one
  machine does not need them, and faking them would add risk for nothing.
- Shift planning, response-time timers and assigning tickets by skill. Queue
  order and a skill filter are enough for a small team.
- Type checking and coverage targets. Tests cover the list above instead.

## Consequences

- A bug that breaks something in the first list is fixed before new work.
- Structure stays: the worker, the raw event log, the approval queue, the
  verify step and the run history are what make the first list true.
