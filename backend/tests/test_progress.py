"""Live progress in the web chat. The reply itself is never streamed: it is
sent whole, after verify."""

import json
from unittest.mock import AsyncMock

from app.agent.progress import TOOL_LABELS, emit_progress, web_progress_publisher
from app.channels.base import OutboundMessage
from app.channels.web import WebAdapter


async def test_progress_and_reply_reach_the_customers_own_channel():
    redis = AsyncMock()
    config = {"configurable": {"progress": web_progress_publisher(redis, "sess-1")}}
    await emit_progress(config, "specialist", "Checking your order", agent="orders")
    await WebAdapter(redis=redis).send(
        OutboundMessage(channel="web", external_thread_id="sess-1", text="hi")
    )
    sent = [call.args for call in redis.publish.call_args_list]
    assert [channel for channel, _ in sent] == ["ws:web:sess-1"] * 2
    assert [json.loads(payload) for _, payload in sent] == [
        {"type": "progress", "stage": "specialist", "agent": "orders",
         "label": "Checking your order"},
        {"type": "reply", "role": "assistant", "text": "hi"},
    ]
    for name, label in TOOL_LABELS.items():  # customers never see tool names
        assert "_" not in label and name not in label


async def test_progress_can_never_break_a_run():
    redis = AsyncMock()
    redis.publish.side_effect = ConnectionError("redis down")
    down = {"configurable": {"progress": web_progress_publisher(redis, "sess-1")}}
    for config in (None, {"configurable": {}}, down):
        await emit_progress(config, "verify", "Double-checking the answer")
