"""The canonical shapes every channel adapter converts to and from.

Adapters contain no LLM and no business logic - they normalize a provider
payload into one InboundMessage and render an OutboundMessage back into the
provider's format. Everything downstream (ingress, the orchestrator) only
ever sees these types, never a raw webhook payload.
"""

import re
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel


class Channel(StrEnum):
    web = "web"
    whatsapp = "whatsapp"
    email = "email"
    voice = "voice"


class ResponseStyle(BaseModel):
    """Per-channel rendering constraints - length budget, formatting, latency."""

    max_length: int
    markdown: bool = False
    latency_budget_ms: int = 10_000


class Attachment(BaseModel):
    url: str
    content_type: str | None = None


class InboundMessage(BaseModel):
    channel: Channel
    external_thread_id: str  # phone number, email thread id, session id
    external_message_id: str  # used for dedupe
    sender_external_id: str  # who sent it, on this channel
    text: str
    subject: str | None = None
    attachments: list[Attachment] = []
    received_at: datetime
    raw: dict = {}  # the untouched provider payload


class OutboundMessage(BaseModel):
    channel: Channel
    external_thread_id: str
    # Email needs it to find the recipient: two customers can share a thread
    conversation_id: int | None = None
    text: str
    role: str = "assistant"  # assistant | human_agent - web chat labels the two differently


class DeliveryReceipt(BaseModel):
    ok: bool
    detail: str | None = None


class ChannelAdapter(Protocol):
    channel: Channel

    async def parse(self, payload: dict) -> InboundMessage: ...
    async def send(self, reply: OutboundMessage) -> DeliveryReceipt: ...
    def style(self) -> ResponseStyle: ...


_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\(([^)]+)\)")
_MD_EMPHASIS_RE = re.compile(r"(\*\*|__|\*|`)")
_URL_RE = re.compile(r"https?://\S+")
# [1], [2, 3], and tool names or raw results the model sometimes cites the same
# way: [list_recent_orders], [orders: []]. A markdown link is left alone.
_SOURCE_MARK_RE = re.compile(
    r"\s*\[(?:\d+(?:\s*,\s*\d+)*|[a-z_]+(?:[:(,](?:[^\[\]]|\[[^\[\]]*\])*)?)\](?!\()"
)


def format_for_style(text: str, style: ResponseStyle) -> str:
    """Enforces a channel's rendering constraints on a generated reply -
    called once, from respond_node, for every channel. Markdown/URL
    stripping is a no-op for channels that allow markdown (web); it's what
    makes WhatsApp and voice's `markdown=False` style() actually mean
    something, rather than just being a declared-but-unenforced field.

    Source marks are for verify and the run trace, which keep them. They mean
    nothing to a customer.
    """
    text = _SOURCE_MARK_RE.sub("", text).strip()
    if not style.markdown:
        text = _MD_LINK_RE.sub(r"\1", text)
        text = _MD_EMPHASIS_RE.sub("", text)
        text = _URL_RE.sub("", text)
        text = re.sub(r" {2,}", " ", text).strip()
    if len(text) > style.max_length:
        text = text[: style.max_length - 1].rstrip() + "…"
    return text
