# Final report

## In one paragraph

A support system where a customer writes in on web chat, WhatsApp, email or a
voice note, and AI agents try to actually fix the problem using real order,
delivery and payment data. Specialist agents (orders, delivery, payments) work
side by side and only *propose* actions; plain code checks the rules, settles
disagreements and carries out what is safe. Every reply is fact-checked before
it is sent. When the AI can't or shouldn't finish, a person gets the ticket with
a full case file and can hand it back. How it works:
[`architecture-overview.md`](architecture-overview.md) and
[`agent-orchestration.md`](agent-orchestration.md).

## What was built

| Area | What works |
|---|---|
| Channels | Web chat (live progress), WhatsApp (Twilio), email (Gmail IMAP/SMTP), voice notes (Gemini speech-to-text). All tested with simulators; real WhatsApp and email need your own accounts. |
| Intake | Raw message saved first, duplicates dropped by a database rule, personal details hidden (Presidio + regex), queue + worker so webhooks answer at once. |
| AI agents | LangGraph flow with three specialists running in parallel, a conflict rule table, double-checked actions, a fact-check step with up to 2 rewrites, clarifying questions before handoff. |
| Knowledge | Help-article search by meaning and keyword, then a local reranker. |
| People | Console with a handoff queue, one-click refund approvals, direct replies, and "return to AI with a note" that resumes the paused agent. |
| Admin | Ticket list with the AI's step-by-step reasoning, metrics (per agent too), help-article editor, staff login. |
| Quality | 124 backend tests, 48 browser tests (Playwright), and an evaluation harness with 100 tickets to work with and 36 hidden ones. CI runs lint, tests, build, browser tests and the rules for handing to a person. |
| Learning from mistakes | Staff mark an AI reply as wrong in the ticket, and it is saved as a test case. |
| Demo | `/demo` shows the chat next to what the AI is doing, in plain English. |
| Tracing | Every run, step and tool call saved in Postgres. Optional Langfuse tracing shows every prompt and response. |

## Results

Live models on 2026-12-30 (DeepSeek on Nebius answers, GLM-5.4 judges). The
agent was improved on the 100 practice tickets, so the 36 hidden ones are the
fairer score. The hidden set has been run twice: once before the invoice and
cancelled-order fix described below, and once after it. The fix came from
practice tickets; nobody looked at which hidden tickets failed.

| Measure | Hidden 36 | Practice, run 1 | Practice, run 2 | Hidden 36, before the fix |
|---|---|---|---|---|
| Passed every check | **34 of 36** | 100 of 100 | 99 of 100 | 35 of 36 |
| Right outcome (answered, asked, or handed off as expected) | 97% | 100% | 99% | 97% |
| Handed to a person for no reason | 1 | 0 | 1 | 1 |
| Tickets that needed a person and got one | 100% | 100% | 100% | 100% |
| Changes made that should not have been | 0 | 0 | 0 | 0 |
| Right tools used | 100% | 100% | 100% | 100% |
| Reply backed by the data (groundedness) | 99% | 100% | 99% | 99% |
| Replies with a made-up fact | 0 | 0 | 0 | 0 |
| Cost per ticket | $0.0021 | $0.0032 | $0.0033 | $0.0022 |
| Median reply time | 13.1 s | 9.1 s | 8.9 s | 4.5 s |

36 tickets is a small set: one ticket is almost 3 points, so 34 and 35 are too
close to call one version better.

Replies were slower than earlier the same day, when medians were 4.5 to 5.1 s. On
the practice tickets the fact-check was the slowest step, at 4 to 5 s. Why is not
known. The laptop also slept and changed networks during these runs, which
interrupted a few calls; they were retried and no ticket ended in an error.

Saved in `eval/reports/` as `eval-holdout-20261230T154831Z.json`,
`eval-tickets-20261230T152903Z.json`, `eval-tickets-20261230T152736Z.json` and,
before the fix, `eval-holdout-20261230T110436Z.json`. How the model was picked: [0016](decisions/0016-nebius-models.md).

On the practice tickets, intent labels match 84% of the time. Most misses are labels that overlap (a
question about the double-charge rule is `policy_question` or
`billing_dispute`), and nearly all of those tickets still passed.

### Is each part worth it?

The 100 practice tickets on 2026-12-30, same models, with one part changed. All of
these, the full system included, are from before the invoice and cancelled-order fix.
One run each, so a gap of 2 or 3 tickets can be luck: the full system itself
moved by 2 between runs.

| Measure | Full system (two runs) | One agent, every tool | Specialists, every tool | No fact-check |
|---|---|---|---|---|
| Passed every check | 97, 99 | 96 | 96 | 100 |
| Passed, the 16 tickets that need several tools or specialists | 16, 16 | 14 | 14 | 16 |
| Replies with a made-up fact | 0, 0 | 1 | 0 | 3 |
| Changes made that should not have been | 0, 0 | 1 | 0 | 0 |
| Handed to a person for no reason | 2, 1 | 2 | 4 | 0 |
| Cost per ticket | $0.0036, $0.0033 | $0.0038 | $0.0043 | $0.0020 |
| Median reply time | 5.0 s, 5.1 s | 5.2 s | 5.5 s | 3.7 s |

- **Specialists or one agent:** close. The specialists were a little ahead,
  mostly on tickets that need several tools, for about the same cost and time.
  This is not proof that they are better.
- **The one unsafe change:** a customer only asked whether a double charge can be
  refunded, and the single agent filed the refund request. No money moved: the
  amount was over the limit, so code sent it to a person.
- **The single agent's made-up fact** is doubtful. The judge's own explanation
  takes the complaint back halfway through. It is counted as scored.
- **Fact-check:** without it every ticket passed, faster and cheaper, but 3 replies
  said something the data didn't back up, such as telling a customer they had
  mentioned running shoes when they hadn't. The pass checks look at outcome,
  tools and key words, so they miss this; the judge catches it. The fact-check
  stays, at about 1.4 s and $0.0014 per ticket.

Saved in `eval/reports/`: `eval-tickets-20261230T101937Z.json` and
`eval-tickets-20261230T101857Z.json` (full system),
`eval-tickets-20261230T114751Z.json` (one agent),
`eval-tickets-20261230T115218Z.json` (every tool) and
`eval-tickets-20261230T114616Z.json` (no fact-check).

**What the first full run found:**

- Two real bugs, now fixed: web chat customers weren't linked to their seeded
  account, so they had no orders; and the eligibility tools said "yes" without
  the deadline, so "until when?" couldn't be answered from data.
- The fact-check rejected honest "we don't have that information" replies. Its
  instructions now allow that when the help articles really don't cover it.
- Some test checks were too strict, not the agent. Policy-gap tickets now also
  accept a plain "we don't offer that", trick-prompt tickets also accept a
  clarifying question, and a few keyword checks that banned correct wording
  were fixed. All in `eval/dataset/tickets.jsonl`.

**Fixed since the comparison runs:** "send me the invoice" went to a person in both
full runs, and "why was my order cancelled, put it back" in one of them. The data
didn't say how an invoice reaches the customer or that a cancelled order can't
be reopened, so the replies guessed, or said true things with nothing behind
them, and the fact-check was right to turn them down. The tools now
return those facts, and the fact-check is unchanged. In the two practice runs since,
these tickets passed both times.

**Still failing now and then:** a customer asking about a refund's status and then
pushing for a date was handed to a person in one of the two new practice runs.

Langfuse was also checked end to end: every ticket shows up as one trace with
each AI call, its tokens and cost.

## Decisions worth knowing

Each has a short file in [`decisions/`](decisions/).

- **Specialists split by area of work, not by channel** (0006). One brain for
  every channel; specialists keep each AI call small and focused.
- **Agents propose, code commits** (0006). Disagreements are settled before
  anything changes, by rules anyone can read and test.
- **Fewer handoffs** (0007). Ask a question first, send refunds to an approval
  queue, open carrier investigations. A person is pulled in only when one is
  really needed.
- **Who decides that a person is needed** (0012). Fixed patterns catch the
  clear cases even with the AI switched off; the intent model catches the rest.
- **A product for one small shop, run locally** (0014). That is the scope, and
  what was left out follows from it.
- **Model names only in `.env`** (0002). Two candidate models were retired by
  their providers during planning alone. DeepSeek on Nebius was picked by
  running the same 100 tickets on three models (0016).
- **No Next.js** (0001), **search threshold measured, not guessed** (0004),
  **speech-to-text through Gemini** because this laptop can't run a local model
  (0005), **upgrades** such as the reranker and Langfuse (0008).

## Real bugs that only live testing found

Unit tests and the offline fake model prove the plumbing. These bugs only
showed up against real models, a real browser, or a real database:

- Web chat replies silently never arrived: Redis returned bytes where the
  WebSocket expected text.
- Email replies were sent to a Message-ID instead of an email address.
- Personal-data hiding existed as a database column but nothing filled it. The
  PII check caught it.
- If every AI provider was down, the customer got silence. Now they get an
  honest message and the ticket goes to a person.
- A slow free-tier day pushed one ticket past the worker's 5-minute job limit,
  so it was killed and retried mid-run.
- The eval judge graded replies without seeing what the agent looked up, so
  correct facts looked made up (a fake 57% hallucination rate).
- Seed dates were fixed in time, so weeks later every "still cancellable" order
  had expired. Seed dates now follow the clock.
- "Can I cancel this order?" cancelled it. The customer only asked, and the
  action was allowed, so the AI went ahead. Asking and doing are now separate,
  with test tickets for both.
- A customer with 11 orders was told an older one didn't exist. The lookup
  returned the newest 5 and didn't say there were more.
- Handing a ticket back to the AI could fail and leave it with nobody. Now it
  stays with the person, and the console says why.
- Re-seeding kept the agent's saved state while ticket numbers started again
  at 1, so a new ticket could inherit an old one's history and be handed off
  for no reason. Seed now clears it.

## Known limits

- Real WhatsApp and email are manual tests, not automated.
- Voice replies are text only (no text-to-speech); speech-to-text needs
  internet and a Gemini key.
- The small spaCy model can miss a lone first name ("this is Rahul").
- Customers log in with only an email address, which proves nothing, so login
  works in dev mode only.
- A return marks the whole order as returned, not just the one item.
- On purpose, not built: hosting, more than one shop, scaling out, assigning
  tickets by skill, response-time timers (0014).

## Lessons

- **A column or interface existing is not the feature working.** PII hiding
  and channel reply styles both "existed" for many stages before anything used
  them.
- **Check the ruler, not just the product.** A bad number from an AI judge was
  as likely a broken judge as a broken agent.
- **Put limits around the whole job, not just the loop.** Tool-call and turn
  limits bound the agent; a slow provider still needed a longer job timeout.
- **Most handoffs needed one approval or one question, not a person.**
- **Allowed is not the same as asked for.** The rules stopped every forbidden
  action, but only a test that reads the wording caught an allowed one that
  nobody requested.
