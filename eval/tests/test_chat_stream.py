"""End-to-end tests for POST /api/chat/stream, /api/voice/transcribe passthrough,
and /api/ingest/upload. No API keys are set, so the deterministic path runs."""

from __future__ import annotations

import base64
import json

import pytest
from fastapi.testclient import TestClient

from api.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY", "HF_TOKEN", "GROQ_API_KEY", "PI_HARNESS_ENABLED"):
        monkeypatch.delenv(k, raising=False)


def _events(body: str) -> list[tuple[str, dict]]:
    out = []
    for block in body.split("\n\n"):
        lines = block.strip().split("\n")
        ev = next((l[6:].strip() for l in lines if l.startswith("event:")), None)
        data = next((l[5:].strip() for l in lines if l.startswith("data:")), None)
        if ev and data:
            out.append((ev, json.loads(data)))
    return out


def test_chat_stream_event_order_and_pii_egress() -> None:
    canary = "alice@example.com"
    r = client.post("/api/chat/stream", json={
        "message": f"Transfer failed for {canary}, phone 9876543210",
        "session_id": "t1",
    })
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/event-stream")
    evs = _events(r.text)
    names = [e for e, _ in evs]
    assert names[0] == "pii_scrubbed"
    assert "swarm_progress" in names
    assert names[-1] == "verdict_ready"
    assert evs[0][1]["masked_count"] >= 2
    assert canary not in r.text and "9876543210" not in r.text


def test_chat_stream_verdict_is_deterministic_without_keys() -> None:
    r = client.post("/api/chat/stream", json={"message": "Service is slow", "session_id": "t2"})
    verdict = dict(_events(r.text))["verdict_ready"]
    assert verdict["severity"] in {"P1", "P2", "P3", "P4"}
    assert 0.0 <= verdict["trust_score"] <= 1.0
    assert "time_saved_min" in verdict["roi"]


def test_chat_stream_attachment_scrubbed() -> None:
    content = base64.b64encode(b"user bob@corp.com key sk-abcdefghijklmnopqrstuvwxyz123456").decode()
    r = client.post("/api/chat/stream", json={
        "message": "analyse", "attachments": [
            {"filename": "a.log", "content_b64": content, "mime_type": "text/plain"}],
    })
    names = [e for e, _ in _events(r.text)]
    assert "attachments_ingested" in names
    assert "bob@corp.com" not in r.text


def test_chat_stream_ssrf_pull_blocked_not_fatal() -> None:
    r = client.post("/api/chat/stream", json={
        "message": "check", "live_pulls": [
            {"kind": "url", "params": {"url": "https://169.254.169.254/latest/meta-data/"}}],
    })
    evs = dict(_events(r.text))
    assert evs["live_data_pulled"]["item_count"] == 0
    assert "verdict_ready" in evs


def test_voice_passthrough_route_scrubs_pii() -> None:
    r = client.post("/api/voice/transcribe", json={
        "audio_b64": "", "passthrough_text": "email me at carol@x.io"})
    assert r.status_code == 200
    body = r.json()
    assert body["source"] == "webspeech_passthrough"
    assert "carol@x.io" not in body["text"]
    assert body["pii_masked_count"] >= 1


def test_ingest_upload_route_rejects_bad_extension_and_scrubs() -> None:
    bad = client.post("/api/ingest/upload", files={"file": ("x.exe", b"MZ", "application/octet-stream")})
    assert bad.status_code == 422
    ok = client.post("/api/ingest/upload", files={"file": ("n.txt", b"mail dave@z.com", "text/plain")})
    assert ok.status_code == 200
    assert "dave@z.com" not in ok.json()["scrubbed_content"]
