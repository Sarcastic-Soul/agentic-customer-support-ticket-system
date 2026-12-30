# 0005 — Voice notes are transcribed by a hosted model, not a local one

**Date:** 2026-09-08 · **Updated:** 2026-12-30 (Groq Whisper replaced by Gemini) · **Status:** accepted

## Context

The first plan was a local speech model (Parakeet, or `faster-whisper` as a
backup). Measured on the build machine before writing any code: about 650 MB of
free memory with 4.7 GB of swap in use, and no GPU. Loading a speech model into
the same long-lived processes that run the api and the worker risked taking the
whole stack down.

Groq's hosted `whisper-large-v3` did the job until December 2026, when the
language model moved to Nebius (0016) and Groq was left with nothing else to do.
Nebius has no speech model. The project already needs a Gemini key for picking
the intent (0009), and Gemini models accept audio.

## Decision

`app/voice/stt.transcribe()` sends the recording to the Gemini model named in
`STT_MODEL`. The instructions are in `prompts/transcribe.md`.

The reply is two fields, `has_speech` and `transcript`, not plain text. Asked in
plain words to write down a **silent** recording, the model invented a whole
complaint, with an order number that doesn't exist. Made to decide first
whether anyone is speaking, it refused 8 of the 9 silent, noisy and humming
test clips that got a reply, and once returned a single nonsense word. A
recording with no speech is an error the customer sees ("please try again"),
never a message.

## Consequences

- One key fewer to set up.
- The free Gemini tier is sometimes busy (503), so a call is tried up to 3 times.
- Voice notes need an internet connection and `GEMINI_API_KEY`. They stay off
  unless `VOICE_ENABLED=true`.
- The model can still make up words for a bad recording. The transcript shows
  in the chat, so the customer can see it.
- Swapping in a local model later means changing this one function.
