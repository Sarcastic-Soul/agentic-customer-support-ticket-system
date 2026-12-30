"""Speech-to-text for voice notes, through a Gemini model that accepts audio.

Local models (Parakeet, faster-whisper) were ruled out by this machine's
memory, and Nebius has no speech model. See
docs/decisions/0005-voice-speech-to-text.md.
"""

import asyncio
import base64
import json

import httpx

from app.agent.prompts import load_prompt
from app.config import settings

# Asked for as typed fields, not plain text: given a silent recording and a
# plain "write down what is said", the model invented a whole complaint with a
# made-up order number. Deciding "is anyone speaking?" first stops that.
REPLY_SCHEMA = {
    "type": "OBJECT",
    "properties": {"has_speech": {"type": "BOOLEAN"}, "transcript": {"type": "STRING"}},
    "required": ["has_speech", "transcript"],
    "propertyOrdering": ["has_speech", "transcript"],
}
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
MAX_TRIES = 3


class TranscriptionError(RuntimeError):
    pass


async def transcribe(audio_bytes: bytes, content_type: str) -> str:
    if not settings.gemini_api_key or not settings.stt_model:
        raise TranscriptionError("voice notes need GEMINI_API_KEY and STT_MODEL")

    # Browsers send "audio/webm;codecs=opus"; Gemini wants the bare type
    mime_type = (content_type or "audio/webm").split(";")[0].strip()
    body = {
        "contents": [{"parts": [
            {"text": load_prompt("transcribe")},
            {"inline_data": {
                "mime_type": mime_type, "data": base64.b64encode(audio_bytes).decode(),
            }},
        ]}],
        "generationConfig": {
            "temperature": 0,
            "responseMimeType": "application/json",
            "responseSchema": REPLY_SCHEMA,
        },
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        for attempt in range(MAX_TRIES):
            try:
                response = await client.post(
                    GEMINI_URL.format(model=settings.stt_model),
                    # in a header, not the URL: httpx logs every URL
                    headers={"x-goog-api-key": settings.gemini_api_key},
                    json=body,
                )
            except httpx.HTTPError as exc:
                raise TranscriptionError(f"transcription failed: {type(exc).__name__}") from exc
            if response.status_code != 503 or attempt + 1 == MAX_TRIES:
                break
            await asyncio.sleep(1 + attempt)  # "high demand", usually gone in a second

    if response.status_code != 200:
        raise TranscriptionError(
            f"transcription failed: {response.status_code} {response.text[:300]}"
        )

    candidates = response.json().get("candidates") or [{}]
    parts = (candidates[0].get("content") or {}).get("parts") or []
    raw = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    try:
        reply = json.loads(raw)
        text = reply["transcript"].strip() if reply["has_speech"] else ""
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise TranscriptionError("transcription returned an unreadable reply") from exc
    if not text:
        raise TranscriptionError("no speech in the recording")
    return text
