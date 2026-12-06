"""
api/voice.py
------------
FastAPI router for voice endpoints.

POST /api/voice/transcribe  — STT: Groq→HF→Gemini→passthrough (4-tier)
POST /api/voice/speak       — TTS: Kokoro-82M via HF→browser fallback

Rate limiting: 10 req/min on transcribe, 10 req/min on speak.
Maximum audio payload: 500 KB (base64-encoded).
"""

from __future__ import annotations

import logging
import os
import re
from typing import Annotated

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, field_validator
from slowapi.util import get_remote_address

from api.ratelimit import limiter
from causecall.auth import authenticate_request
from causecall.store import get_state_store
from engine.ai_runtime import bind_session_provider_budget, reset_session_provider_budget
from engine.voice import VoiceTranscriber, VoiceSpeaker

logger = logging.getLogger("causecall.api.voice")

router = APIRouter(prefix="/api/voice", tags=["voice"])

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MAX_AUDIO_B64_BYTES: int = 500 * 1024  # 500 KB of base64 text
"""Upper bound on the base64-encoded audio string length before decoding."""

_NONPRINTABLE_RE = re.compile(r"[^\x09\x0a\x0d\x20-\x7e\x80-\xff]")
"""Strip control characters from text fields (keep tab, LF, CR, printable ASCII, and Latin-1)."""


# ---------------------------------------------------------------------------
# Request / response models
# ---------------------------------------------------------------------------

class TranscribeRequest(BaseModel):
    """Body for ``POST /api/voice/transcribe``.

    Attributes:
        audio_b64:  Base64-encoded audio bytes.
        mime_type:  MIME type of the audio, e.g. ``"audio/webm"``.
    """

    audio_b64: str = Field(default="", description="Base64-encoded audio bytes.")
    passthrough_text: str | None = Field(
        default=None,
        max_length=4000,
        description="Browser Web Speech transcript; skips server STT and is PII-scrubbed.",
    )
    mime_type: str = Field(
        default="audio/webm",
        description='MIME type of the audio payload, e.g. "audio/webm".',
    )

    @field_validator("audio_b64")
    @classmethod
    def _check_size(cls, v: str) -> str:
        if len(v.encode()) > _MAX_AUDIO_B64_BYTES:
            raise ValueError(
                f"audio_b64 exceeds maximum allowed size of {_MAX_AUDIO_B64_BYTES // 1024} KB"
            )
        return v

    @field_validator("mime_type")
    @classmethod
    def _sanitize_mime(cls, v: str) -> str:
        # Strip non-printable chars; keep only the first 128 characters.
        return _NONPRINTABLE_RE.sub("", v)[:128].strip()


class TranscribeResponse(BaseModel):
    text: str
    confidence: float
    source: str
    pii_masked_count: int = 0

    # Convenience aliases
    @property
    def transcript(self) -> str:
        return self.text

    @property
    def scrubbed_transcript(self) -> str:
        return self.text

    @property
    def stt_provider(self) -> str:
        return self.source


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post(
    "/transcribe",
    response_model=TranscribeResponse,
    summary="Transcribe base64-encoded audio via Gemini multimodal.",
    response_description="Transcribed text with confidence and source provenance.",
)
@limiter.limit("10/minute")
async def transcribe_audio(
    request: Request,  # required by slowapi for IP extraction
    body: TranscribeRequest,
) -> TranscribeResponse:
    """Transcribe a base64-encoded audio clip.

    The audio is decoded and forwarded to Gemini multimodal.
    If the ``audio_b64`` field is empty the endpoint returns an empty
    transcript rather than raising an error.

    Rate limit: **10 requests per minute per IP**.
    Maximum payload: **500 KB** (base64-encoded).

    Args:
        request: Injected FastAPI ``Request`` object (used by the rate limiter).
        body:    Validated request body.

    Returns:
        :class:`TranscribeResponse` with ``text``, ``confidence``, and
        ``source``.

    Raises:
        HTTPException 422: Pydantic validation failure (payload too large,
            invalid MIME type, etc.).
        HTTPException 500: Unexpected server-side error.
    """
    logger.debug(
        "transcribe_audio called from %s, mime=%s, b64_len=%d",
        get_remote_address(request),
        body.mime_type,
        len(body.audio_b64),
    )
    session = None
    store = None
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)

    tok = bind_session_provider_budget(store, session.session_id) if (store is not None and session is not None) else None
    try:
        transcriber = VoiceTranscriber()
        result = await transcriber.transcribe(
            audio_b64=body.audio_b64,
            mime_type=body.mime_type,
            passthrough_text=body.passthrough_text,
        )
    except Exception as exc:
        logger.exception("Unexpected error in transcribe_audio: %s", exc)
        raise HTTPException(status_code=500, detail="Audio transcription failed.") from exc
    finally:
        if tok is not None:
            reset_session_provider_budget(tok)

    return TranscribeResponse(
        text=result.text,
        confidence=result.confidence,
        source=result.source,
        pii_masked_count=result.pii_masked_count,
    )
# ---------------------------------------------------------------------------

class SpeakRequest(BaseModel):
    brief_text: str = Field(..., max_length=1000, description="Text to convert to speech.")


class SpeakResponse(BaseModel):
    audio_base64: str = ""
    mime_type: str = "audio/wav"
    tts_provider: str = "browser_speech_synthesis"
    fallback: str = ""
    brief_text: str = ""


@router.post("/speak", response_model=SpeakResponse, summary="Generate spoken audio for a brief text.")
@limiter.limit("10/minute")
async def speak_brief(request: Request, body: SpeakRequest) -> SpeakResponse:
    """
    Generate a spoken executive brief from *brief_text*.

    T1: Kokoro-82M via HF Inference Router (HF_TOKEN required).
    T2: Returns ``{ fallback: "browser_speech_synthesis", brief_text }`` so the
        UI can call ``window.speechSynthesis.speak()`` without error.

    Rate limit: **10 requests per minute per IP**.
    """
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    try:
        speaker = VoiceSpeaker()
        result = await speaker.speak(body.brief_text)
        return SpeakResponse(
            audio_base64=result.audio_base64,
            mime_type=result.mime_type,
            tts_provider=result.tts_provider,
            fallback=result.fallback,
            brief_text=result.brief_text,
        )
    except Exception as exc:
        logger.exception("speak_brief error: %s", exc)
        raise HTTPException(status_code=500, detail="TTS generation failed.") from exc
