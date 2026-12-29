"""Voice channel ingress: a REST upload endpoint for the web widget's
record button. Unlike Twilio/IMAP this is our own frontend calling our own
API directly - no provider signature to verify and no retry storm to guard
against - but it goes through the same ingest_message pipeline and worker
hand-off every other channel uses.
"""

import uuid

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels.voice import VoiceAdapter
from app.config import settings
from app.core.customer_auth import CustomerSession, get_current_customer
from app.db.session import get_session
from app.ingress.pipeline import ingest_message
from app.logging import get_logger
from app.voice.stt import TranscriptionError
from app.workers.queue import enqueue_handle_message

router = APIRouter(prefix="/channels/voice", tags=["channels"])
WEB_CHANNEL = "web"
logger = get_logger(__name__)


@router.post("/upload")
async def voice_upload(
    file: UploadFile = File(...),
    customer: CustomerSession = Depends(get_current_customer),
    session: AsyncSession = Depends(get_session),
) -> dict:
    if not settings.voice_enabled:
        raise HTTPException(404, "voice channel is disabled")

    audio_bytes = await file.read()

    adapter = VoiceAdapter()
    try:
        inbound = await adapter.parse(
            {
                "session_id": customer.email,
                "audio_bytes": audio_bytes,
                "content_type": file.content_type or "audio/webm",
                "external_message_id": str(uuid.uuid4()),
            }
        )
    except TranscriptionError as exc:
        logger.warning(
            "voice_transcription_failed", customer_id=customer.customer_id, error=str(exc)
        )
        raise HTTPException(502, "could not transcribe voice note - please try again") from exc

    # Ingested as channel "web", not "voice": the note comes from the web chat
    # window, whose session is registered under channel "web". Identity and
    # conversation are both keyed by channel, so under "voice" the same
    # browser session became a new anonymous customer in a separate
    # conversation - no orders, no history, replies out of context. The raw
    # payload still records that it arrived as audio.
    message = await ingest_message(
        session,
        channel=WEB_CHANNEL,
        external_thread_id=inbound.external_thread_id,
        sender_external_id=inbound.sender_external_id,
        text=inbound.text,
        external_message_id=inbound.external_message_id,
        raw_payload={**inbound.raw, "modality": "voice"},
    )
    message_id = message.id if message is not None else None
    await session.commit()

    if message_id is not None:
        await enqueue_handle_message(message_id)

    return {"transcript": inbound.text}
