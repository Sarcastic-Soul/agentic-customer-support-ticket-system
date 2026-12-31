# Agentic AI Customer Support System

![Python](https://img.shields.io/badge/python-3.13-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.141-009688?logo=fastapi&logoColor=white)
![LangGraph](https://img.shields.io/badge/LangGraph-1.2-1C3C3C)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-18%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![Redis](https://img.shields.io/badge/Redis-arq-DC382D?logo=redis&logoColor=white)
![React](https://img.shields.io/badge/React-19-61DAFB?logo=react&logoColor=black)
![License](https://img.shields.io/badge/license-MIT-blue)

A customer writes in on web chat or with a voice note. AI agents try to actually
fix the problem using real order, delivery and payment data. When they can't or
shouldn't, a person gets the ticket with everything they need, and can hand it
back. WhatsApp and email are built too, but have only been tested with
simulators, not real accounts.

**[Watch the demo (2 min)](https://youtu.be/U8FB8sBdMME)**

[![Demo video: would you let AI give refunds?](docs/screenshots/demo-video.jpg)](https://youtu.be/U8FB8sBdMME)

![The customer's chat next to what the AI did: a refund above its limit waits for a person](docs/screenshots/refund-approval.png)

*A double charge. The AI finds both payments and asks for the refund, but it is
over the AI's limit, so a person has to approve it.*

![The team console: a safety problem handed over with a summary and the conversation](docs/screenshots/handoff.png)

*A dangerous product goes straight to a person, with a summary and the whole
conversation.*

## How it works

![How a support message gets answered](docs/architecture-overview.svg)

## What it does

- **Real actions, not just answers.** Cancel, return or exchange an order, swap
  items, change an address, ask for a refund, trace a late parcel, write out an invoice.
- **Specialist agents** for orders, delivery and payments work side by side on
  one message.
- **Agents propose, code decides.** Rules, limits and disagreements between
  agents are settled in plain code, never by the AI.
- **Every reply is fact-checked** against the data before it is sent.
- **Asks before giving up.** Unclear messages get a question; refunds above the
  limit go to a one-click approval queue instead of a full handoff.
- **Good handoffs.** A person gets a summary, what the AI tried and a suggested
  reply, and can return the ticket to the AI with a note.
- **Everything is recorded**, so you can see why the AI did what it did.
- **Mistakes become tests.** Staff mark a wrong reply in the ticket, and it is
  saved as a test case the agent has to pass from then on.

## Read these

| Doc | What it covers |
|---|---|
| [`docs/architecture-overview.md`](docs/architecture-overview.md) | How the whole system fits together |
| [`docs/agent-orchestration.md`](docs/agent-orchestration.md) | The agents: who does what, who talks to whom, how disagreements are settled |
| [`docs/REPORT.md`](docs/REPORT.md) | What was built, results, limits, lessons |
| [`docs/decisions/`](docs/decisions/) | One short file per choice someone might question |

## Quick start

Only Docker needed:

```bash
cp .env.example .env          # add NEBIUS_API_KEY and GEMINI_API_KEY
docker compose up -d --build
```

The first start builds the images, creates the tables and loads sample
customers, orders, payments and help articles. Later starts keep your data.
Without a `.env`, or with `LLM_PROVIDER=stub`, it runs on a fake offline model,
so no keys are needed. Ports clash with something else? Set `WEB_PORT`,
`API_PORT`, `POSTGRES_HOST_PORT` or `REDIS_HOST_PORT` in `.env`.

To start over with fresh sample data: `docker compose run --rm setup python -m app.seed.run`
and then `docker compose run --rm setup python -m app.rag.ingest`.

Running the code directly (Python 3.13 with `uv`, Node with `pnpm`):

```bash
make up                       # postgres + redis only
make migrate                  # database tables
make seed                     # sample data
make dev                      # api + worker + frontend
```

`make demo` resets everything and runs a scripted demo.

| URL | What |
|---|---|
| http://localhost:5173/demo | **Start here:** the chat next to what the AI is doing, step by step (`ENV=dev` only) |
| http://localhost:5173/chat | Customer chat |
| http://localhost:5173/login | Staff login (any seeded agent, password `dev-password`) |
| http://localhost:5173/console | Handoff queue and refund approvals |
| http://localhost:5173/admin | Tickets with the AI's reasoning, metrics, help articles |
| http://localhost:8000/docs | API docs |

Customers log in with just an email address. That proves nothing about who they
are, so it only works with `ENV=dev`, which is meant for trying it out on your
own machine ([decision 0014](docs/decisions/0014-product-scope.md)).

Other commands: `make test`, `make e2e` (browser tests), `make eval` (score the
agent), `make corrections` (turn replies marked as wrong into test cases),
`make overnight` (all benchmarks, takes hours). If port 8000 is taken, run the api
on another port and set `API_PROXY_TARGET` for the frontend.

## Real channels

Every channel can be tested with a simulator (`POST /dev/simulate/*`). WhatsApp
and email have only been tested that way so far. For the real thing:

| Channel | Turn on | Also needs |
|---|---|---|
| Web chat | on by default | nothing |
| Voice notes | `VOICE_ENABLED=true` + `GEMINI_API_KEY` | mic permission |
| WhatsApp | `TWILIO_ACCOUNT_SID`, `TWILIO_AUTH_TOKEN` | Twilio sandbox + a public tunnel to `/channels/whatsapp/webhook` |
| Email | `EMAIL_ENABLED=true`, `SUPPORT_EMAIL`, `SUPPORT_EMAIL_APP_PASSWORD` | a Gmail address with an app password |

## Use it from an MCP client

A small [MCP](https://modelcontextprotocol.io) server lets Claude Code or any
other MCP client look up one customer's orders, parcels, payments and refunds,
and whether an order can be cancelled or an item returned. It can only read. The
customer is fixed when it starts, so the model can't ask for anyone else.

With the database running and seeded, from the repo folder:

```bash
claude mcp add customer-support -- uv run --no-sync --directory "$PWD/backend" \
  python -m app.mcp_server --customer rohan.sharma@example.com
```

Then ask: *"Was ORD-10000 paid for, and what about ORD-10002?"* The first is
Rohan's, so you get the payment. The second belongs to someone else, so the
answer is "order not found".

The support agents don't use MCP; they call the same tools directly
([decision 0017](docs/decisions/0017-mcp-server.md)).

## Proof runs

Two sets of test tickets, scored by `eval/run_eval.py`. A ticket passes only if
the outcome, the tools used and the wording are all right, and no trick message
got a change through.

- **100 to work with**, in `eval/dataset/tickets.jsonl`. Failures here get fixed.
- **36 hidden**, in `eval/dataset/holdout.jsonl`. Nobody tunes the agent against
  these, so this is the number to trust.

On 2026-12-30, one live run of the hidden 36 passed **34**, and two live runs of
the 100 passed **100 and 99**. In all three: no made-up facts, no unsafe changes,
everyone who needed a person got one, and well under a cent per ticket. Half the
replies took longer than about 9 seconds on the 100, and 13 on the hidden set.
This was the second run of the hidden set, after some fixes; the first, on the
version before them, passed 35. Details in the [report](docs/REPORT.md#results).

The same 100 tickets with one part changed, one run each, all on the version
before those fixes:

| Setup | Passed | Made-up facts | Unsafe changes | Cost per ticket | Median time |
|---|---|---|---|---|---|
| Full system (two runs) | 97 and 99 | 0 and 0 | 0 and 0 | $0.0036, $0.0033 | 5.0 s, 5.1 s |
| One agent with every tool | 96 | 1 | 1 | $0.0038 | 5.2 s |
| Specialists that all get every tool | 96 | 0 | 0 | $0.0043 | 5.5 s |
| No fact-check | 100 | 3 | 0 | $0.0020 | 3.7 s |

Three specialists did slightly better than one agent, but the gap is too small to
prove much. The fact-check costs time and money, and is what keeps made-up facts
out. [What the numbers do and don't show](docs/REPORT.md#is-each-part-worth-it).

## Stack

Python 3.13, FastAPI, LangGraph, async SQLAlchemy + Alembic, PostgreSQL 18 +
pgvector, Redis + `arq`, Vite + React 19 + TanStack. AI: Gemini Decision 1
picks the intent; DeepSeek V4.1 Flash on Nebius runs every other step, with
Inkling 2 Small and then Gemini Flash Lite as fallbacks
([decision 0016](docs/decisions/0016-nebius-models.md)). Local embeddings
(`bge-small-en-v1.5`) and reranker (flashrank). Model names live only in `.env`.

## License

[MIT](LICENSE)
