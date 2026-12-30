"""VoiceAdapter and the generic ResponseStyle formatting it exercises.
The speech model itself is never called here.
"""

import json
from unittest.mock import AsyncMock

import httpx
import pytest

from app.channels.base import OutboundMessage, ResponseStyle, format_for_style
from app.channels.voice import VoiceAdapter
from app.voice.stt import TranscriptionError, transcribe


async def test_a_recording_becomes_text_or_says_it_failed(monkeypatch):
    recording = {"session_id": "sess-1", "audio_bytes": b"fake", "content_type": "audio/webm"}
    adapter = VoiceAdapter(redis=AsyncMock())
    monkeypatch.setattr("app.channels.voice.transcribe", AsyncMock(return_value="where is it"))
    inbound = await adapter.parse(recording)
    assert (inbound.channel, inbound.external_thread_id, inbound.sender_external_id) == (
        "voice", "sess-1", "sess-1",
    )
    assert inbound.text == "where is it"

    failure = AsyncMock(side_effect=TranscriptionError("empty audio"))
    monkeypatch.setattr("app.channels.voice.transcribe", failure)
    with pytest.raises(TranscriptionError):
        await adapter.parse(recording)


async def test_a_silent_recording_never_becomes_a_message(monkeypatch):
    """A silent note once came back as a made-up complaint about a made-up order."""
    monkeypatch.setattr("app.voice.stt.settings.gemini_api_key", "test")
    monkeypatch.setattr("app.voice.stt.settings.stt_model", "test-model")
    said = {"has_speech": True, "transcript": " where is it "}
    for status, reply, text in [
        (200, said, "where is it"),
        (200, {"has_speech": False, "transcript": "my order ORD-1 is wrong"}, None),
        (200, {"has_speech": True, "transcript": ""}, None),
        (200, "not the fields we asked for", None),
        (500, said, None),
    ]:
        body = {"candidates": [{"content": {"parts": [{"text": json.dumps(reply)}]}}]}
        post = AsyncMock(return_value=httpx.Response(status, json=body))
        monkeypatch.setattr("app.voice.stt.httpx.AsyncClient.post", post)
        if text:
            assert await transcribe(b"audio", "audio/webm;codecs=opus") == text
            sent = post.call_args.kwargs["json"]["contents"][0]["parts"][1]["inline_data"]
            assert sent["mime_type"] == "audio/webm"
        else:
            with pytest.raises(TranscriptionError):
                await transcribe(b"audio", "audio/webm")


async def test_the_reply_goes_to_the_open_chat_window():
    redis = AsyncMock()
    adapter = VoiceAdapter(redis=redis)
    receipt = await adapter.send(
        OutboundMessage(channel="voice", external_thread_id="sess-1", text="hi")
    )
    assert receipt.ok and redis.publish.call_args.args[0] == "ws:web:sess-1"
    assert not adapter.style().markdown and adapter.style().max_length <= 400


def test_replies_are_cleaned_up_for_the_channel():
    link = "See **our policy** [here](https://example.com/policy) for details."
    assert format_for_style(link, ResponseStyle(max_length=500, markdown=True)) == link
    assert format_for_style(link, ResponseStyle(max_length=500, markdown=False)) == (
        "See our policy here for details."
    )
    long = format_for_style("a" * 50, ResponseStyle(max_length=20, markdown=True))
    assert len(long) == 20 and long.endswith("\u2026")

    # source marks are for the checker, never for the customer
    for draft, sent in [
        ("Refunds take 5-7 days [1]. It starts in 24 hours [1, 3].",
         "Refunds take 5-7 days. It starts in 24 hours."),
        ("I couldn't find any orders [list_recent_orders]. Which one is it?",
         "I couldn't find any orders. Which one is it?"),
        ("No orders in our records [orders: []]. Which one is it?",
         "No orders in our records. Which one is it?"),
        ("Your order [ORD-10004] has shipped.", "Your order [ORD-10004] has shipped."),
    ]:
        for markdown in (True, False):
            style = ResponseStyle(max_length=500, markdown=markdown)
            assert format_for_style(draft, style) == sent


async def test_voice_upload_joins_the_web_chat_customer_and_conversation(session, monkeypatch):
    """A voice note from the web chat window must land in the same customer
    and conversation as typed messages from that browser session."""
    import uuid

    from app.core.customer_auth import CustomerSession
    from app.ingress.pipeline import ingest_message
    from app.ingress.voice import voice_upload

    monkeypatch.setattr("app.ingress.voice.settings.voice_enabled", True)
    monkeypatch.setattr(
        "app.channels.voice.transcribe", AsyncMock(return_value="and where is my refund")
    )
    monkeypatch.setattr("app.ingress.voice.enqueue_handle_message", AsyncMock())
    monkeypatch.setattr("app.ingress.voice.VoiceAdapter", lambda: VoiceAdapter(redis=AsyncMock()))

    sess_id = f"voice-test-{uuid.uuid4()}"
    typed = await ingest_message(
        session, channel="web", external_thread_id=sess_id, sender_external_id=sess_id,
        text="where is my order", external_message_id=f"{sess_id}-typed", raw_payload={},
    )
    conversation_id = typed.conversation_id
    await session.commit()

    class FakeUpload:
        content_type = "audio/webm"

        async def read(self):
            return b"audio"

    customer = CustomerSession(customer_id=typed.conversation.customer_id, email=sess_id)
    result = await voice_upload(file=FakeUpload(), customer=customer, session=session)
    assert result == {"transcript": "and where is my refund"}

    from sqlalchemy import select

    from app.models import Message

    voice_msg = (
        await session.execute(
            select(Message).where(
                Message.conversation_id == conversation_id,
                Message.direction == "inbound",
                Message.body == "and where is my refund",
            )
        )
    ).scalar_one()
    assert voice_msg.channel == "web"
