# 0017 - A read-only MCP server

Date: 2026-12-30

## Context

The order, parcel and payment lookups only worked inside our own agents. Anyone
using Claude Code or another MCP client had no way to ask "where is this
customer's parcel?" without opening the console or the database.

The agents don't need MCP. They call their tools as Python functions in the same
process, and still do.

## Decision

`app/mcp_server.py` offers seven lookups over MCP: list orders, one order, its
parcel, its payments, a refund's status, and whether it can be cancelled or an
item returned.

- **Same tools, not copies.** It calls `execute_tool()` from the registry, so the
  checks, the per-customer scoping and the `tool_calls` log are the ones the
  agents use.
- **The customer is set when the server starts** (`--customer`), and no tool
  takes one. A model that sends a customer id anyway has it ignored.
- **No writes.** Refunds and cancellations are in the same registry, so the
  server only runs names on its own short list. If a write is ever added, it has
  to go through `authorize()` and the approval queue like any other.
- **Local only, over stdio.** The client starts it on the same machine.

## Why

It is a small, real use of the per-customer rule: the same guard that stops a
trick message from reading someone else's order also holds when the model on the
other end isn't ours. It is also here to show how the tools fit a standard
protocol, and that is said plainly: the product works the same without it.

## Consequences

- `--customer` is not a login. Whoever can start the server can already reach the
  database. Offering it over the network would need a real sign-in first.
- Lookups made this way are in `tool_calls` with no ticket.
- `mcp` is one more package to keep up to date.
