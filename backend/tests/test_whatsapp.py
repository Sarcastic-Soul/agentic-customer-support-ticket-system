"""No real Twilio account needed: WhatsAppAdapter takes an injectable
twilio.rest.Client, so send() is tested against a mock rather than a live
API. Signature verification is tested against the real twilio SDK's
RequestValidator - we generate a genuinely valid signature the same way
Twilio would, rather than trusting our own re-implementation of their HMAC
scheme (docs recommend never hand-rolling that check).
"""

import base64
import hashlib
import hmac
from unittest.mock import AsyncMock, MagicMock

import httpx

from app.channels.base import OutboundMessage
from app.channels.whatsapp import OUTSIDE_WINDOW_ERROR_CODE, WhatsAppAdapter
from app.ingress.whatsapp import verify_signature
from app.voice.stt import TranscriptionError


def _twilio_signature(auth_token: str, url: str, params: dict) -> str:
    """Reimplements Twilio's documented signing algorithm (sort params,
    concatenate key+value onto the URL, HMAC-SHA1, base64) - the same
    computation their own RequestValidator does internally, used here only
    to produce a genuinely valid signature to test against, not as the
    production verification path (that stays app/ingress/whatsapp.py using
    the real SDK).
    """
    data = url
    for key in sorted(params.keys()):
        data += key + params[key]
    computed = hmac.new(auth_token.encode(), data.encode(), hashlib.sha1).digest()
    return base64.b64encode(computed).decode()


PHONE = "+919800000001"


def _payload(**extra) -> dict:
    return {"From": f"whatsapp:{PHONE}", "Body": "", "MessageSid": "SM1"} | extra


def _media(content_type: str) -> dict:
    return _payload(MediaUrl0="https://api.twilio.com/media/x", MediaContentType0=content_type)


async def test_reading_a_message(monkeypatch):
    transcribe = AsyncMock(return_value="where is my order")
    monkeypatch.setattr("app.channels.whatsapp.transcribe", transcribe)

    async def download(self, url, auth=None):
        return httpx.Response(200, content=b"ogg", request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", download)
    adapter = WhatsAppAdapter(client=MagicMock())

    text = await adapter.parse(_payload(Body="where is my order?"))
    assert (text.channel, text.external_thread_id, text.sender_external_id) == (
        "whatsapp", PHONE, PHONE,
    )
    assert (text.external_message_id, text.text) == ("SM1", "where is my order?")
    assert text.attachments == []

    photo = await adapter.parse(_media("image/jpeg"))
    assert photo.attachments[0].content_type == "image/jpeg"
    assert photo.attachments[0].url == "https://api.twilio.com/media/x"
    assert photo.text == "" and not transcribe.called

    voice_note = await adapter.parse(_media("audio/ogg"))
    assert voice_note.text == "where is my order"

    transcribe.side_effect = TranscriptionError("empty audio")
    unclear = await adapter.parse(_media("audio/ogg"))
    assert "could not be transcribed" in unclear.text


async def test_sending_reports_what_happened(monkeypatch):
    class WindowClosedError(Exception):
        code = OUTSIDE_WINDOW_ERROR_CODE

    reply = OutboundMessage(channel="whatsapp", external_thread_id=PHONE, text="hi")
    twilio = MagicMock()
    twilio.messages.create.return_value = MagicMock(sid="SMout")
    receipt = await WhatsAppAdapter(client=twilio).send(reply)
    assert receipt.ok and receipt.detail == "SMout"
    assert twilio.messages.create.call_args.kwargs["to"] == f"whatsapp:{PHONE}"

    for error in (RuntimeError("Twilio is down"), WindowClosedError("24 hours passed")):
        twilio.messages.create.side_effect = error
        assert not (await WhatsAppAdapter(client=twilio).send(reply)).ok

    monkeypatch.setattr("app.channels.whatsapp.settings.twilio_account_sid", "")
    receipt = await WhatsAppAdapter().send(reply)
    assert not receipt.ok and "not set up" in receipt.detail


def test_only_twilio_can_call_the_webhook(monkeypatch):
    settings, path = "app.ingress.whatsapp.settings", "/channels/whatsapp/webhook"
    monkeypatch.setattr(f"{settings}.twilio_auth_token", "test-auth-token")
    monkeypatch.setattr(f"{settings}.public_base_url", "https://example.ngrok.app")
    form = {"Body": "hello", "From": f"whatsapp:{PHONE}"}
    good = _twilio_signature("test-auth-token", f"https://example.ngrok.app{path}", form)

    monkeypatch.setattr(f"{settings}.twilio_validate_signature", True)
    assert verify_signature(path, form, good)
    assert not verify_signature(path, form | {"Body": "give me a refund"}, good)
    assert not verify_signature(path, form, None)
    monkeypatch.setattr(f"{settings}.twilio_validate_signature", False)
    assert verify_signature(path, form, None)
