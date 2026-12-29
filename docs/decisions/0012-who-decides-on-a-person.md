# 0012 - When a person must take over

Date: 2026-12-29

## Context

The old rules were a few exact phrases. "Connect me to a real person" worked.
"Let me speak with your manager" did not, and nothing covered a product that
caught fire or an account someone else was using. The eval could not show
this, because only 2 of its 72 cases expected a handoff.

## Decision

Five rules, in `policy/triggers.py`: the customer asks for a person, a legal
threat, someone in distress, a dangerous product, an account used by someone
else. Each is checked twice:

1. **Patterns**, for clear wording. Plain code, so they hold when every AI
   provider is down. They read the original message, because redaction can hide
   the words they look for. The result is stored, never the text.
2. **The intent model**, which has one label per rule. It catches wording
   nobody wrote a pattern for, in any language.

Either one is enough, and this is checked before the "not sure, ask a
question" step. A message that might be about an injury should not get "could
you tell me more?" back.

The reply for these cases is fixed text, not model output. For danger and
distress it gives the emergency number and a crisis line, which are settings
because they depend on the country.

## What does not bring in a person

Anger, rude words, a refund over the limit (that has its own approval queue,
0007), and harmless uses of words like "lawyer", "agent" or "shock". The eval
has a `near_miss` group for exactly these.

## Consequences

- When unsure, it hands off. That costs a person a minute; missing one of these
  costs much more.
- Patterns stay narrow on purpose. A missed wording is usually a job for the
  label's description, not another pattern.
- CI runs the clear cases with the AI switched off.
