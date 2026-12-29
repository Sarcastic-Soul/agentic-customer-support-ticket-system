# 0015 - A quiet ticket counts as solved

Date: 2026-12-29

## Context

Customers rarely say "thanks, that fixed it". They just stop writing. So
tickets the AI had answered stayed open forever, and "resolved by the AI alone"
on the metrics page was always empty.

## Decision

A job in the worker closes a ticket after 24 hours with no new message
(`conversation_idle_hours`, `core/tickets.py`):

| Last thing that happened | Closed as |
|---|---|
| The AI answered | `ai_resolved` |
| The AI asked a question and got no reply | `abandoned` |
| A person was involved at any point | `human_resolved` |

It never closes a ticket that a person has, that waits for a refund approval, or
that nobody answered. The solved time is the time of the answer, not of the
clean-up.

## Why not ask "did this help?"

Few people answer, and the ones who do are mostly the unhappy ones. It is also
one more message in a WhatsApp thread.

## Consequences

- "Resolved by the AI" means "answered, and the customer did not come back
  within a day". Someone who gave up counts as solved. The metrics page says
  what the number means.
- The eval is the measure of whether answers are right. This number is not.
