"""
Tests for the upgraded engine/voice.py pipeline.

Covers:
  - Passthrough path (Web Speech API text, no Gemini call)
  - PII scrubbing on transcripts
  - Empty audio returns empty result
  - VoiceSpeaker fallback when no HF_TOKEN
  - TTSResult fields
"""

from __future__ import annotations

import asyncio
import pytest
from engine.voice import VoiceTranscriber, VoiceSpeaker, VoiceTranscriptResult, TTSResult


# ---------------------------------------------------------------------------
# STT — passthrough path
# ---------------------------------------------------------------------------
def test_passthrough_basic() -> None:
    t = VoiceTranscriber()
    result = asyncio.run(
        t.transcribe("", passthrough_text="Transfer rejected at 4 PM IST")
    )
    assert result.source == "webspeech_passthrough"
    assert result.text == "Transfer rejected at 4 PM IST"
    assert result.confidence == 1.0


def test_passthrough_pii_scrubbed() -> None:
    t = VoiceTranscriber()
    result = asyncio.run(
        t.transcribe("", passthrough_text="Call alice@example.com about transfer 9876543210")
    )
    assert "alice@example.com" not in result.text
    assert "9876543210" not in result.text
    assert result.pii_masked_count >= 2


def test_passthrough_empty_string() -> None:
    t = VoiceTranscriber()
    result = asyncio.run(t.transcribe("", passthrough_text=""))
    assert result.source == "empty"
    assert result.text == ""
    assert result.confidence == 0.0


def test_passthrough_whitespace_only() -> None:
    t = VoiceTranscriber()
    result = asyncio.run(t.transcribe("", passthrough_text="   \n  "))
    assert result.source == "empty"


# ---------------------------------------------------------------------------
# STT — empty audio bytes
# ---------------------------------------------------------------------------
def test_empty_audio_b64_returns_empty() -> None:
    t = VoiceTranscriber()
    result = asyncio.run(t.transcribe(""))
    assert result.source == "empty"
    assert result.text == ""


def test_invalid_b64_returns_empty() -> None:
    t = VoiceTranscriber()
    result = asyncio.run(t.transcribe("not-valid-base64!!!"))
    assert result.source == "empty"


# ---------------------------------------------------------------------------
# STT — result aliases
# ---------------------------------------------------------------------------
def test_result_aliases() -> None:
    r = VoiceTranscriptResult(text="hello", confidence=0.9, source="groq_whisper")
    assert r.transcript == "hello"
    assert r.scrubbed_transcript == "hello"
    assert r.stt_provider == "groq_whisper"


# ---------------------------------------------------------------------------
# TTS — fallback when no HF_TOKEN
# ---------------------------------------------------------------------------
def test_tts_fallback_no_token(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
    speaker = VoiceSpeaker()
    result = asyncio.run(speaker.speak("Investigation complete. Root cause identified."))
    assert result.tts_provider == "browser_speech_synthesis"
    assert result.fallback == "browser_speech_synthesis"
    assert len(result.brief_text) > 0
    assert result.audio_base64 == ""


def test_tts_empty_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("HUGGINGFACE_TOKEN", raising=False)
    speaker = VoiceSpeaker()
    result = asyncio.run(speaker.speak(""))
    assert isinstance(result, TTSResult)
    assert result.tts_provider == "browser_speech_synthesis"
