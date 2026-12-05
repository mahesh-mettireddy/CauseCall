"""
engine/voice.py
---------------
Full-duplex open-source voice pipeline for CauseCall.

STT — 4-tier descending chain (POST /api/voice/transcribe):
  T1: Groq whisper-large-v3-turbo          (GROQ_API_KEY)
  T2: HF Inference Router whisper-large-v3-turbo  (HF_TOKEN)
  T3: Gemini multimodal                    (GEMINI_API_KEY / Vertex)
  T4: Browser passthrough text             (zero-key fallback)

TTS — spoken executive brief (POST /api/voice/speak):
  T1: Kokoro-82M via HF Inference Router   (HF_TOKEN)
  T2: Browser speechSynthesis (fallback)   (zero-key)

All transcripts are automatically scrubbed via PIIGuard before return.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from dataclasses import dataclass
from typing import Literal

logger = logging.getLogger("causecall.voice")

__all__ = [
    "VoiceTranscriptResult",
    "TTSResult",
    "VoiceTranscriber",
    "VoiceSpeaker",
]

# ---------------------------------------------------------------------------
# Sanitisation helper (uses PIIGuard; falls back to control-char strip)
# ---------------------------------------------------------------------------
try:
    from engine.pii_guard import get_pii_guard as _get_guard

    def _sanitize(text: str) -> str:
        return _get_guard().scrub(text, max_chars=4000).scrubbed_text

except Exception:
    _CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

    def _sanitize(text: str) -> str:  # type: ignore[misc]
        return _CTRL_RE.sub("", text)[:4000]


# ---------------------------------------------------------------------------
# STT result
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class VoiceTranscriptResult:
    text: str
    confidence: float
    source: Literal["groq_whisper", "hf_whisper", "gemini", "webspeech_passthrough", "empty"]
    pii_masked_count: int = 0

    # Back-compat alias
    @property
    def scrubbed_transcript(self) -> str:
        return self.text

    @property
    def transcript(self) -> str:
        return self.text

    @property
    def stt_provider(self) -> str:
        return self.source


# ---------------------------------------------------------------------------
# TTS result
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class TTSResult:
    audio_base64: str = ""
    mime_type: str = "audio/wav"
    tts_provider: str = "browser_speech_synthesis"
    fallback: str = ""         # "browser_speech_synthesis" if no audio
    brief_text: str = ""       # always populated for browser fallback


# ---------------------------------------------------------------------------
# STT — VoiceTranscriber
# ---------------------------------------------------------------------------
_TRANSCRIPTION_SYSTEM_PROMPT = (
    "You are a highly accurate speech transcription assistant. "
    "Return ONLY valid JSON — no markdown — "
    'in this exact schema: {"text": "<verbatim transcript>", "confidence": <0.0-1.0>}. '
    "If the audio is silent, return {\"text\": \"\", \"confidence\": 0.0}."
)


class VoiceTranscriber:
    """4-tier STT chain: Groq → HF Whisper → Gemini → passthrough."""

    async def transcribe(
        self,
        audio_b64: str,
        mime_type: str = "audio/webm",
        *,
        passthrough_text: str | None = None,
    ) -> VoiceTranscriptResult:
        # --- T4: Browser passthrough ----------------------------------------
        if passthrough_text is not None:
            clean = _sanitize(passthrough_text).strip()
            if not clean:
                return VoiceTranscriptResult(text="", confidence=0.0, source="empty")
            scrubbed, count = self._scrub_count(passthrough_text)
            clean2 = scrubbed.strip()
            if not clean2:
                return VoiceTranscriptResult(text="", confidence=0.0, source="empty")
            return VoiceTranscriptResult(
                text=clean2, confidence=1.0,
                source="webspeech_passthrough", pii_masked_count=count,
            )

        # Decode audio
        try:
            audio_bytes = base64.b64decode(audio_b64)
        except Exception:
            return VoiceTranscriptResult(text="", confidence=0.0, source="empty")
        if not audio_bytes:
            return VoiceTranscriptResult(text="", confidence=0.0, source="empty")

        # --- T1: Groq whisper-large-v3-turbo --------------------------------
        groq_key = (import_env("GROQ_API_KEY") or "").strip()
        if groq_key:
            result = await self._try_groq_whisper(audio_bytes, groq_key)
            if result is not None:
                return result

        # --- T2: HF Inference Router whisper --------------------------------
        hf_token = (import_env("HF_TOKEN") or import_env("HUGGINGFACE_TOKEN") or "").strip()
        if hf_token:
            result = await self._try_hf_whisper(audio_bytes, hf_token)
            if result is not None:
                return result

        # --- T3: Gemini multimodal ------------------------------------------
        result = await self._try_gemini(audio_bytes, mime_type)
        if result is not None:
            return result

        return VoiceTranscriptResult(text="", confidence=0.0, source="empty")

    # ------------------------------------------------------------------
    # Tier implementations
    # ------------------------------------------------------------------
    async def _try_groq_whisper(
        self, audio_bytes: bytes, api_key: str
    ) -> VoiceTranscriptResult | None:
        try:
            import httpx as _httpx
            import io as _io

            files = {"file": ("audio.webm", _io.BytesIO(audio_bytes), "audio/webm")}
            data = {"model": "whisper-large-v3-turbo", "response_format": "verbose_json"}

            resp = await _async_post_multipart(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {api_key}"},
                files=files,
                data=data,
            )
            if resp is None:
                return None
            text = str(resp.get("text", "")).strip()
            if not text:
                return None
            scrubbed, count = self._scrub_count(text)
            return VoiceTranscriptResult(
                text=scrubbed, confidence=0.95,
                source="groq_whisper", pii_masked_count=count,
            )
        except Exception as exc:
            logger.warning("Groq Whisper STT failed: %s", exc)
            return None

    async def _try_hf_whisper(
        self, audio_bytes: bytes, hf_token: str
    ) -> VoiceTranscriptResult | None:
        try:
            import httpx as _httpx

            resp = await _async_post_bytes(
                "https://router.huggingface.co/hf-inference/models/"
                "openai/whisper-large-v3-turbo",
                headers={
                    "Authorization": f"Bearer {hf_token}",
                    "Content-Type": "audio/webm",
                },
                data=audio_bytes,
            )
            if resp is None:
                return None
            text = str(resp.get("text", "")).strip()
            if not text:
                return None
            scrubbed, count = self._scrub_count(text)
            return VoiceTranscriptResult(
                text=scrubbed, confidence=0.90,
                source="hf_whisper", pii_masked_count=count,
            )
        except Exception as exc:
            logger.warning("HF Whisper STT failed: %s", exc)
            return None

    async def _try_gemini(
        self, audio_bytes: bytes, mime_type: str
    ) -> VoiceTranscriptResult | None:
        try:
            from engine.ai_runtime import get_ai_runtime
            from google.genai import types as genai_types  # type: ignore[import]

            runtime = get_ai_runtime()
            config = genai_types.GenerateContentConfig(
                system_instruction=_TRANSCRIPTION_SYSTEM_PROMPT,
                response_mime_type="application/json",
                temperature=0.0,
            )
            model = runtime.status.models[0] if runtime.status.models else "gemini-4-hydrogen"
            raw = await runtime.generate_multimodal_json(
                model=model,
                prompt="Transcribe the attached audio.",
                image_bytes=audio_bytes,
                mime_type=mime_type,
                config=config,
                operation="voice_transcription",
            )
            if not raw:
                return None
            parsed = json.loads(raw)
            text = str(parsed.get("text", "")).strip()
            if not text:
                return None
            conf = max(0.0, min(1.0, float(parsed.get("confidence", 0.7))))
            scrubbed, count = self._scrub_count(text)
            return VoiceTranscriptResult(
                text=scrubbed, confidence=conf,
                source="gemini", pii_masked_count=count,
            )
        except Exception as exc:
            logger.warning("Gemini STT failed: %s", exc)
            return None

    @staticmethod
    def _scrub_count(text: str) -> tuple[str, int]:
        try:
            from engine.pii_guard import get_pii_guard
            r = get_pii_guard().scrub(text)
            return r.scrubbed_text, r.total_masked
        except Exception:
            return _sanitize(text), 0


# ---------------------------------------------------------------------------
# TTS — VoiceSpeaker
# ---------------------------------------------------------------------------
_KOKORO_HF_URL = (
    "https://router.huggingface.co/hf-inference/models/hexgrad/Kokoro-82M"
)


class VoiceSpeaker:
    """Generate a spoken executive brief from text."""

    async def speak(self, brief_text: str) -> TTSResult:
        """
        Generate audio for *brief_text*.

        T1: Kokoro-82M via HF Inference Router (HF_TOKEN)
        T2: Browser speechSynthesis fallback (always succeeds)
        """
        clean = _sanitize(brief_text).strip()
        if not clean:
            return TTSResult(
                tts_provider="browser_speech_synthesis",
                fallback="browser_speech_synthesis",
                brief_text=brief_text,
            )

        hf_token = (import_env("HF_TOKEN") or import_env("HUGGINGFACE_TOKEN") or "").strip()
        if hf_token:
            result = await self._try_kokoro(clean, hf_token)
            if result is not None:
                return result

        # Fallback — tell the UI to use speechSynthesis
        return TTSResult(
            tts_provider="browser_speech_synthesis",
            fallback="browser_speech_synthesis",
            brief_text=clean,
        )

    async def _try_kokoro(self, text: str, hf_token: str) -> TTSResult | None:
        try:
            audio_bytes = await _async_post_bytes_raw(
                _KOKORO_HF_URL,
                headers={
                    "Authorization": f"Bearer {hf_token}",
                    "Content-Type": "application/json",
                },
                json_body={"inputs": text},
            )
            if not audio_bytes:
                return None
            audio_b64 = base64.b64encode(audio_bytes).decode("ascii")
            return TTSResult(
                audio_base64=audio_b64,
                mime_type="audio/wav",
                tts_provider="kokoro_82m",
            )
        except Exception as exc:
            logger.warning("Kokoro TTS failed: %s", exc)
            return None


# ---------------------------------------------------------------------------
# Async HTTP helpers (no global client — avoids resource leak in tests)
# ---------------------------------------------------------------------------
def import_env(key: str) -> str | None:
    import os
    return os.getenv(key)


async def _async_post_multipart(
    url: str, headers: dict, files: dict, data: dict
) -> dict | None:
    import io
    import httpx

    try:
        async with httpx.AsyncClient(timeout=15.0) as client:
            resp = await client.post(url, headers=headers, files=files, data=data)
        if not resp.is_success:
            logger.warning("POST %s returned %d", url, resp.status_code)
            return None
        return resp.json()
    except Exception as exc:
        logger.warning("_async_post_multipart failed: %s", exc)
        return None


async def _async_post_bytes(url: str, headers: dict, data: bytes) -> dict | None:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, headers=headers, content=data)
        if not resp.is_success:
            logger.warning("POST %s returned %d", url, resp.status_code)
            return None
        return resp.json()
    except Exception as exc:
        logger.warning("_async_post_bytes failed: %s", exc)
        return None


async def _async_post_bytes_raw(
    url: str, headers: dict, json_body: dict
) -> bytes | None:
    import httpx

    try:
        async with httpx.AsyncClient(timeout=20.0) as client:
            resp = await client.post(url, headers=headers, json=json_body)
        if not resp.is_success:
            logger.warning("POST %s returned %d", url, resp.status_code)
            return None
        return resp.content
    except Exception as exc:
        logger.warning("_async_post_bytes_raw failed: %s", exc)
        return None
