"""The MCP server, called through a real MCP client (in memory, and once as the
separate process an MCP client would start)."""

import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest_asyncio
from mcp import Client, StdioServerParameters
from shop import make_customer, make_order, payment_of
from sqlalchemy import select

from app.config import settings
from app.mcp_server import READ_ONLY_TOOLS, build_server
from app.models import CustomerIdentity, ToolCall
from app.tools.registry import get_tool_spec

BACKEND = Path(__file__).resolve().parents[1]


@pytest_asyncio.fixture
async def shop(session):
    """Two customers with an order each, and a way to connect as the first."""
    me, other = await make_customer(session), await make_customer(session)
    session.add(CustomerIdentity(customer_id=me.id, channel="web", external_id=me.email))
    mine = await make_order(session, customer=me)
    theirs = await make_order(session, customer=other)

    @asynccontextmanager
    async def sessions():
        yield session

    return build_server(me.email, sessions), mine, theirs, other


async def test_only_lookups_are_offered_and_none_takes_a_customer(shop):
    server, mine, *_ = shop
    async with Client(server) as client:
        tools = (await client.list_tools()).tools
        assert {t.name for t in tools} == set(READ_ONLY_TOOLS)
        for tool in tools:
            assert not get_tool_spec(tool.name).write
            assert tool.annotations.read_only_hint
            assert set(tool.input_schema.get("properties", {})) <= {
                "order_number", "sku", "txn_ref"
            }

        # in the registry, but not on offer
        refused = await client.call_tool(
            "request_cancellation", {"order_number": mine.order_number, "reason": "x"}
        )
    assert refused.is_error and mine.status == "confirmed"


async def test_one_customer_cannot_read_anothers_order(shop, session):
    server, mine, theirs, other = shop
    async with Client(server) as client:
        own = await client.call_tool("get_order", {"order_number": mine.order_number})
        assert own.structured_content["order_number"] == mine.order_number

        # naming the other customer changes nothing: the argument is dropped
        listed = await client.call_tool("list_recent_orders", {"customer_id": other.id})
        numbers = [o["order_number"] for o in listed.structured_content["orders"]]
        assert numbers == [mine.order_number]

        number = {"order_number": theirs.order_number, "customer_id": other.id}
        for tool, args in [
            ("get_order", number),
            ("track_shipment", number),
            ("list_transactions_for_order", number),
            ("check_cancellation_eligibility", number),
            ("check_return_eligibility", number | {"sku": "TST-SHIRT-M"}),
            ("get_refund_status", {"txn_ref": payment_of(theirs)}),
        ]:
            result = await client.call_tool(tool, args)
            assert result.is_error, tool
            assert result.structured_content["error"].endswith("_not_found"), tool

    logged = (
        await session.execute(select(ToolCall.tool_name).where(ToolCall.ticket_id.is_(None)))
    ).scalars().all()
    assert set(READ_ONLY_TOOLS) <= set(logged)


async def test_it_runs_as_a_separate_process():
    """What an MCP client really does. Reads the sample data."""
    server = StdioServerParameters(
        command=sys.executable,
        args=["-m", "app.mcp_server", "--customer", "rohan.sharma@example.com"],
        cwd=BACKEND,
        env={"DATABASE_URL": settings.database_url},
    )
    async with Client(server) as client:
        assert len((await client.list_tools()).tools) == len(READ_ONLY_TOOLS)
        # his, and one of another customer's
        order = await client.call_tool("get_order", {"order_number": "ORD-10000"})
        assert order.structured_content["status"] == "delivered"
        assert (await client.call_tool("get_order", {"order_number": "ORD-10002"})).is_error
        bad = await client.call_tool("get_order", {})
        assert bad.is_error and bad.structured_content["error"] == "invalid_arguments"
