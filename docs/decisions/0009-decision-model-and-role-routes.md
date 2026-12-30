# 0009 — Decision model for intent, model per role

**Date:** 2026-12-02 · **Status:** accepted; the models in point 3 and the
TokenRouter and Groq parts are replaced by 0016 · **Amends:** 0002 (model selection)

## Context

Every LLM call went through one provider pair (`LLM_PROVIDER` then
`LLM_FALLBACK_PROVIDER`). Two things changed:

- **DeepSeek through TokenRouter** (free, OpenAI-compatible) was more accurate
  than Gemini Flash Lite on a 135-case Bitext intent test (94% vs 90%), but it
  writes out its reasoning first, so each call takes 5-20 s instead of ~1 s.
  With DeepSeek on every role, a ticket took about 60-70 s and `verify` hit the
  30 s timeout.
- **Gemini Decision 1** (Decisions API, same Gemini key) answers typed
  questions with calibrated probabilities instead of generating text. Intent
  routing only needs a label and a confidence we can trust. Today the
  confidence comes from the classify prompt asking the model to rate itself,
  and `INTENT_CONFIDENCE_MIN` hands off on that number.

Measured on our 55 labelled eval cases, same `classify_node` code:

| Engine | Intent accuracy | Median time | Below `INTENT_CONFIDENCE_MIN` | Errors |
|---|---|---|---|---|
| Gemini Decision 1 | 74.5% | 0.9 s | 2 | 0 |
| Gemini 3.5 Flash Lite (prompt) | 70.9% | 1.7 s | 3 | 1 |
| DeepSeek v4.1 Flash (prompt) | 67.3% | 14.1 s | 11 | 7 |

Most remaining misses are sibling labels where the expected label is itself
debatable (`policy_question` vs `refund_status`).

## Decision

1. **`CLASSIFY_ENGINE=decision`.** `classify` asks Decision 1 one `choice`
   question (intent, descriptions in `prompts/classify_decision.md`) and one
   `noul` question (needs account data). Any error falls back to the prompt
   classifier, so the graph never depends on it.
2. **Two-part messages.** When the second choice has probability ≥ 0.25 it
   becomes `secondary_intent`, and the confidence used for routing is the two
   together. Otherwise "where is my order, and I was charged twice" (0.58 /
   0.41) would look unsure and be handed off.
3. **`ROUTE_<ROLE>=provider:model,...`** per role, tried in order. Specialists
   got their own role (`specialist`) because they shared `reason` with
   `answer`. Current routes: DeepSeek first for every role, Groq
   `openai/gpt-oss-120b` second. Gemini Flash Lite is left out: its 500
   requests/day ran out during the first full eval run, and so did Groq
   `gpt-oss-20b`'s 200k tokens/day. The eval judge (`ROUTE_JUDGE`) runs on Gemma 4
   31B then 26B (14.4K requests/day, and a different model family from the
   one being judged).
4. **Calls fail over fast.** SDK-level retries are off (`max_retries=0`); our
   own loop retries. A provider that answers with a quota error is skipped for
   60 s, so later calls go straight to the next one. TokenRouter's free
   DeepSeek returns 429 under parallel load, so the benchmark runs go one at a
   time or two at a time, and a case whose every provider failed is rerun as a
   fresh conversation (`--retries`).
5. Model ids stay in `.env` only (non-negotiable 6). Empty routes keep the old
   provider-pair behaviour; `LLM_PROVIDER=stub` ignores routes.

## Consequences

- `classify` is no longer an LLM call in the normal path: faster, and the
  confidence threshold now acts on a calibrated number.
- The Decisions API was found by probing (`POST /v1beta/decisions`,
  `criteria` is an object of label → description). It is not in the
  generate-content docs and may change; the fallback covers that.
- TypeSafe's Jev model asks the same kinds of questions, but it is waitlisted,
  so it was not tried.
- Free tiers: Decision 1 allows 200 RPM / 10K RPD, far above Flash Lite's
  15 RPM / 500 RPD. That also takes one call per ticket off Flash Lite.

## Update, 2026-12-29: Gemini Flash Lite first

TokenRouter stopped accepting our key (401), so every call lost a try before
falling back. The routes are now Gemini 3.5 Flash Lite, then Gemini 3.1 Flash
Lite, then Groq `openai/gpt-oss-120b`. Flash Lite was left out before because
500 requests a day ran out; the two Gemini models have separate limits, and the
Redis cache makes reruns cheap. The judge moved to Groq, because Gemma 4 31B
timed out at 45 s. Everything else in this file still holds.
