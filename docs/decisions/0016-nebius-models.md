# 0016 - DeepSeek on Nebius for everything except the intent

Date: 2026-12-30 · Replaces the model choice in 0002 and 0009

## Context

The free tiers got in the way. TokenRouter stopped accepting our key, Groq and
Gemini ran out of daily calls partway through a test run, and calls had to be
slowed down to stay under the limits. Nebius is paid, and one key gives access
to many open models.

## Decision

| Step | Model |
|---|---|
| Pick the intent | `gemini-decision-1` (unchanged, 0009) |
| Specialists, write the reply, handoff summary | DeepSeek V4.1 Flash, thinking off |
| Fact-check | DeepSeek V4.1 Flash, light thinking |
| If that fails | Inkling 2 Small, then Gemini 3.5 Flash Lite |
| Grade the eval | GLM-5.4 (not one of the models it grades) |

TokenRouter and Groq are gone, and so are the settings for a fixed pair of
providers. There is one list, `LLM_ROUTE`, and `ROUTE_<STEP>` for a step that
needs its own.

## How it was picked

First a short test of typed replies and tool calls on the likely models. Then
the same 100 tickets, live, no cache:

| Setup | Passed | Handed over for no reason | Made-up facts | Median reply | Cost per ticket |
|---|---|---|---|---|---|
| DeepSeek, thinking off everywhere | 94 | 6 | 0% | 4.3 s | $0.0028 |
| DeepSeek, light thinking for specialists and fact-check | 97 | 0 | 1% | 5.7 s | $0.0037 |
| Inkling 2 Small, thinking off | 98 | 2 | 1% | 6.4 s | $0.0035 |
| gpt-oss-120b, light thinking | 83 | 4 | 1% | 5.7 s | $0.0015 |

- **gpt-oss-120b** is the cheapest, but it skipped lookups it needed.
- **Inkling** scored about the same as DeepSeek (one or two tickets is noise),
  but was slower and 7 of its calls failed and had to be retried, against 0
  to 2 for DeepSeek. It is the first fallback.
- **The fact-check has to think.** With thinking off it turned down correct
  replies, for example calling a refund due in three days "roughly a year out".
- The specialists don't. They picked the right tools 100% of the time without
  it, so they stay fast.

## What the test also found

Nobody told the AI today's date. "Is it coming today?" got "I can't confirm
that's today". Every prompt can now use `{today}`. The fact-check also turned
down "I'm an AI assistant" for having no source, and the judge didn't know the
date either. With those three fixed, the final setup passed **97 and 99 of 100**
in two runs, with no made-up facts.

The table above is from before those fixes, so compare its rows with each
other, not with the final numbers.

## Consequences

- Testing costs money: about $0.35 for 100 tickets, plus the judge.
- The intent and voice notes still use the free Gemini tier. If it runs out,
  the intent is picked by DeepSeek instead; voice notes stop working.
- Nebius drops old model versions. The names are in `.env`, and swapping one
  means running the 100 tickets again.
