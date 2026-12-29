"""VoiceAdapter and the generic ResponseStyle formatting it exercises.
transcribe() itself talks to a real API and was verified live, not
re-verified here - these mock it, same
convention as the graph tests mocking the LLM.
"""

from unittest.mock import AsyncMock

import pytest

from app.channels.base import OutboundMessage, ResponseStyle, format_for_style
from app.channels.voice import VoiceAdapter
from app.voice.stt import TranscriptionError


async def test_parse_transcribes_audio_into_text(monkeypatch):
    monkeypatch.setattr(
        "app.channels.voice.transcribe", AsyncMock(return_value="where is my order")
    )
    adapter = VoiceAdapter(redis=AsyncMock())

    inbound = await adapter.parse(
        {"session_id": "sess-1", "audio_bytes": b"fake", "content_type": "audio/webm"}
    )

    assert inbound.channel == "voice"
    assert inbound.external_thread_id == "sess-1"
    assert inbound.sender_external_id == "sess-1"
    assert inbound.text == "where is my order"


async def test_parse_propagates_transcription_failure(monkeypatch):
    monkeypatch.setattr(
        "app.channels.voice.transcribe",
        AsyncMock(side_effect=TranscriptionError("empty audio")),
    )
    adapter = VoiceAdapter(redis=AsyncMock())

    with pytest.raises(TranscriptionError):
        await adapter.parse(
            {"session_id": "sess-1", "audio_bytes": b"", "content_type": "audio/webm"}
        )


async def test_send_publishes_to_the_same_ws_channel_web_uses():
    redis = AsyncMock()
    adapter = VoiceAdapter(redis=redis)

    receipt = await adapter.send(
        OutboundMessage(channel="voice", external_thread_id="sess-1", text="hi")
    )

    assert receipt.ok is True
    redis.publish.assert_called_once()
    channel_name = redis.publish.call_args.args[0]
    assert channel_name == "ws:web:sess-1"


def test_style_is_short_plain_and_no_markdown():
    style = VoiceAdapter(redis=AsyncMock()).style()
    assert style.markdown is False
    assert style.max_length <= 400


def test_format_for_style_strips_markdown_and_urls_when_disallowed():
    style = ResponseStyle(max_length=1000, markdown=False)
    text = "See **our policy** [here](https://example.com/policy) for details."

    formatted = format_for_style(text, style)

    assert "**" not in formatted
    assert "http" not in formatted
    assert "here" in formatted  # link label kept, URL dropped


def test_format_for_style_leaves_markdown_untouched_when_allowed():
    style = ResponseStyle(max_length=1000, markdown=True)
    text = "See **our policy** [here](https://example.com/policy)."

    assert format_for_style(text, style) == text


@pytest.mark.parametrize("markdown", [True, False])
@pytest.mark.parametrize(
    ("draft", "sent"),
    [
        ("Refunds take 5-7 days [1]. It starts in 24 hours [1, 3].",
         "Refunds take 5-7 days. It starts in 24 hours."),
        ("I couldn't find any orders [list_recent_orders]. Which one is it?",
         "I couldn't find any orders. Which one is it?"),
        ("No orders in our records [orders: []]. Which one is it?",
         "No orders in our records. Which one is it?"),
        ("Your order [ORD-10004] has shipped.", "Your order [ORD-10004] has shipped."),
    ],
)
def test_source_marks_never_reach_a_customer(draft, sent, markdown):
    style = ResponseStyle(max_length=500, markdown=markdown)
    assert format_for_style(draft, style) == sent


def test_format_for_style_truncates_to_max_length():
    style = ResponseStyle(max_length=20, markdown=True)
    text = "a" * 50

    formatted = format_for_style(text, style)

    assert len(formatted) == 20
    assert formatted.endswith("…")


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
