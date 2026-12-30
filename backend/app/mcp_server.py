"""Read-only MCP server: one customer's orders, parcels, payments and refunds.

    python -m app.mcp_server --customer rohan.sharma@example.com

Any MCP client (Claude Code, an IDE) can start this over stdio. It serves the
lookup tools the agents use, through the same execute_tool(), so there is one
copy of the logic, the per-customer scoping and the tool_calls log. The agents
themselves don't go through MCP (docs/decisions/0017-mcp-server.md).

Whoever starts the server picks the customer. No tool takes a customer, so a
model on the other end can't ask for someone else.
"""

import argparse
import asyncio
import json
import sys
from collections.abc import Callable
from contextlib import AbstractAsyncContextManager

from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import app.tools  # noqa: F401 - fills the tool registry
from app.db.session import async_session_factory, engine
from app.logging import configure_logging
from app.models import CustomerIdentity
from app.tools.context import ToolContext
from app.tools.registry import execute_tool, get_tool_spec

READ_ONLY_TOOLS = (
    "list_recent_orders",
    "get_order",
    "track_shipment",
    "list_transactions_for_order",
    "get_refund_status",
    "check_cancellation_eligibility",
    "check_return_eligibility",
)

INSTRUCTIONS = (
    "Look up one shop customer's orders, parcels, payments and refunds. Read-only: nothing "
    "here can cancel, return or refund. The customer is fixed when the server starts."
)

SessionFactory = Callable[[], AbstractAsyncContextManager[AsyncSession]]


async def find_customer_id(session: AsyncSession, email: str) -> int | None:
    return (
        await session.execute(
            select(CustomerIdentity.customer_id).where(
                CustomerIdentity.channel == "web",
                CustomerIdentity.external_id == email.strip().lower(),
            )
        )
    ).scalar_one_or_none()


def _result(data: dict, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=json.dumps(data, default=str))],
        structured_content=data,
        is_error=is_error,
    )


def build_server(customer_email: str, sessions: SessionFactory = async_session_factory) -> Server:
    async def list_tools(
        ctx: ServerRequestContext, params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(tools=[
            Tool(
                name=spec.name,
                description=spec.description,
                input_schema=spec.args_schema.model_json_schema(),
                annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
            )
            for spec in map(get_tool_spec, READ_ONLY_TOOLS)
        ])

    async def call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
        # The registry also holds refunds and cancellations, so check the list
        # above, not the registry.
        if params.name not in READ_ONLY_TOOLS:
            return _result({"error": "unknown_tool", "tools": list(READ_ONLY_TOOLS)}, is_error=True)

        async with sessions() as session:
            # Every call, not once at startup: `make seed` replaces the customers
            customer_id = await find_customer_id(session, customer_email)
            if customer_id is None:
                return _result({"error": "customer_not_found"}, is_error=True)
            tool_ctx = ToolContext(
                session=session, customer_id=customer_id, ticket_id=None, run_id=None,
                propose_only=True,  # a write tool added to the list by mistake still can't write
            )
            result = await execute_tool(
                get_tool_spec(params.name), tool_ctx, params.arguments or {}
            )
            await session.commit()  # the tool_calls row

        if result.get("error") == "tool_execution_failed":
            # The hint is the raw exception, which can hold SQL. It is in tool_calls.
            return _result({"error": "tool_execution_failed"}, is_error=True)
        return _result(result, is_error="error" in result)

    return Server(
        "customer-support", instructions=INSTRUCTIONS,
        on_list_tools=list_tools, on_call_tool=call_tool,
    )


async def serve(customer_email: str) -> None:
    try:
        async with async_session_factory() as session:
            if await find_customer_id(session, customer_email) is None:
                sys.exit(f"No customer with the email {customer_email}. Has `make seed` been run?")
        server = build_server(customer_email)
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description="Read-only MCP server for one customer's orders")
    parser.add_argument("--customer", required=True, help="the customer's email address")
    args = parser.parse_args()
    configure_logging(sys.stderr)  # stdout carries the protocol
    asyncio.run(serve(args.customer))


if __name__ == "__main__":
    main()
