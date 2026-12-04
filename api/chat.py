"""
api/chat.py
-----------
POST /api/chat/stream â€” real-time SSE streaming chat orchestrator.

Accepts:
  { message, session_id, attachments[], live_pulls[], voice_mode }

Streams live JSON SSE events:
  pii_scrubbed         â†’ { masked_count, categories, latency_ms }
  attachments_ingested â†’ { files_count, chars_parsed }
  live_data_pulled     â†’ { sources[], item_count, latency_ms }
  swarm_progress       â†’ { harness, tier_used, specialists_active }
  verdict_ready        â†’ { severity, trust_score, sla_risk, roi,
                            citations[], executive_summary, spoken_brief }
  error                â†’ { message }
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from api.ratelimit import limiter

logger = logging.getLogger("triagepilot.api.chat")

router = APIRouter(prefix="/api/chat", tags=["chat"])


# ---------------------------------------------------------------------------
# Request model
# ---------------------------------------------------------------------------
class AttachmentItem(BaseModel):
    filename: str
    content_b64: str          # base64-encoded file bytes
    mime_type: str = "application/octet-stream"


class LivePullItem(BaseModel):
    kind: str                 # "github", "osv", "url"
    params: dict[str, str]


class ChatStreamRequest(BaseModel):
    message: str
    session_id: str = "default"
    attachments: list[AttachmentItem] = []
    live_pulls: list[LivePullItem] = []
    voice_mode: bool = False


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------
def _sse(event_type: str, data: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


def _err(message: str) -> str:
    return _sse("error", {"message": message})


# ---------------------------------------------------------------------------
# Stream generator
# ---------------------------------------------------------------------------
async def _stream_chat(req: ChatStreamRequest) -> AsyncIterator[str]:  # noqa: C901
    try:
        # ------------------------------------------------------------------ #
        # 1. PII scrub the inbound message
        # ------------------------------------------------------------------ #
        t0 = time.perf_counter()
        from engine.pii_guard import get_pii_guard
        guard = get_pii_guard()
        scrub_result = guard.scrub(req.message)
        pii_ms = int((time.perf_counter() - t0) * 1000)

        yield _sse("pii_scrubbed", {
            "masked_count": scrub_result.total_masked,
            "categories": list(scrub_result.entity_counts.keys()),
            "latency_ms": pii_ms,
        })
        clean_message = scrub_result.scrubbed_text

        # ------------------------------------------------------------------ #
        # 2. Ingest attachments
        # ------------------------------------------------------------------ #
        attachment_texts: list[str] = []
        total_chars = 0
        if req.attachments:
            import base64
            from engine.ingest import ingest_file
            for att in req.attachments:
                try:
                    raw = base64.b64decode(att.content_b64)
                    result = ingest_file(att.filename, raw, att.mime_type)
                    if result.scrubbed_content:
                        attachment_texts.append(
                            f"[Attachment: {att.filename}]\n{result.scrubbed_content}"
                        )
                        total_chars += result.char_count
                except Exception as exc:
                    logger.warning("Attachment ingest failed: %s", exc)

        if req.attachments:
            yield _sse("attachments_ingested", {
                "files_count": len(req.attachments),
                "chars_parsed": total_chars,
            })

        # ------------------------------------------------------------------ #
        # 3. Live data pulls
        # ------------------------------------------------------------------ #
        live_context_items: list[dict[str, Any]] = []
        if req.live_pulls:
            t1 = time.perf_counter()
            from engine.live_connectors import (
                pull_github_issues, pull_osv_cves, pull_live_status, ConnectorError
            )
            sources: list[str] = []
            for pull in req.live_pulls:
                try:
                    if pull.kind == "github":
                        items = await asyncio.to_thread(pull_github_issues, pull.params.get("owner_repo", ""))
                        live_context_items.extend(items)
                        sources.append(f"github:{pull.params.get('owner_repo','')}")
                    elif pull.kind == "osv":
                        items = await asyncio.to_thread(
                            pull_osv_cves,
                            pull.params.get("package", ""),
                            pull.params.get("ecosystem", "PyPI"),
                        )
                        live_context_items.extend(items)
                        sources.append(f"osv:{pull.params.get('package','')}")
                    elif pull.kind == "url":
                        item = await asyncio.to_thread(pull_live_status, pull.params.get("url", ""))
                        live_context_items.append(item)
                        sources.append(pull.params.get("url", ""))
                except ConnectorError as exc:
                    logger.warning("Live pull blocked: %s", exc)
                except Exception as exc:
                    logger.warning("Live pull error: %s", exc)

            live_ms = int((time.perf_counter() - t1) * 1000)
            yield _sse("live_data_pulled", {
                "sources": sources,
                "item_count": len(live_context_items),
                "latency_ms": live_ms,
            })

        # ------------------------------------------------------------------ #
        # 4. Build enriched prompt and run through Pi harness / ai_runtime
        # ------------------------------------------------------------------ #
        from engine.pi_harness import get_pi_harness
        harness = get_pi_harness()

        context_parts: list[str] = [clean_message]
        if attachment_texts:
            context_parts.append("\n\n## Attached Files\n" + "\n\n".join(attachment_texts))
        if live_context_items:
            live_summary = guard.scrub(json.dumps(live_context_items[:5], indent=2, default=str), max_chars=6000).scrubbed_text
            context_parts.append(f"\n\n## Live Operational Data\n```json\n{live_summary}\n```")

        full_prompt = (
            "You are TriagePilot, a senior SRE incident analyst. "
            "Analyse the following and return a JSON verdict with keys: "
            "severity (P1-P4), trust_score (0.0-1.0), sla_risk (LOW/MEDIUM/HIGH), "
            "executive_summary (2-3 sentences), citations (list of source refs), "
            "spoken_brief (1 sentence for TTS). "
            "Cite only verifiable facts from the provided context.\n\n"
            + "\n".join(context_parts)
        )

        yield _sse("swarm_progress", {
            "harness": harness.harness_label,
            "tier_used": "pending",
            "specialists_active": 5,
        })

        raw_response = await harness.generate(full_prompt, operation="chat_verdict")

        # ------------------------------------------------------------------ #
        # 5. Parse verdict and compute deterministic telemetry
        # ------------------------------------------------------------------ #
        verdict: dict[str, Any] = {
            "severity": "P3",
            "trust_score": 0.5,
            "sla_risk": "MEDIUM",
            "executive_summary": raw_response or "Analysis complete. Review attached evidence.",
            "citations": [],
            "spoken_brief": "Analysis complete.",
        }
        if raw_response:
            try:
                # Strip markdown fences if present
                text = raw_response.strip()
                fence = text.find("{")
                if fence > 0:
                    text = text[fence:]
                rfence = text.rfind("}")
                if rfence != -1:
                    text = text[: rfence + 1]
                parsed = json.loads(text)
                verdict.update({k: v for k, v in parsed.items() if k in verdict})
            except (json.JSONDecodeError, ValueError):
                # Keep defaults
                pass

        # Clamp trust_score
        try:
            verdict["trust_score"] = max(0.0, min(1.0, float(verdict["trust_score"])))
        except (TypeError, ValueError):
            verdict["trust_score"] = 0.5

        # Deterministic ROI
        from engine.telemetry import TelemetrySnapshot, compute_roi, get_telemetry_store
        snap = TelemetrySnapshot(
            investigation_id=f"chat-{req.session_id}-{int(time.time())}",
            ticket_class="CHAT",
            trust_score=float(verdict["trust_score"]),
            verdict=str(verdict.get("severity", "P3")),
            wall_ms=int((time.perf_counter() - t0) * 1000),
            model_calls=1,
            tokens_used=len(full_prompt) // 4,
            cost_usd=0.0,
            escalation_prevented=float(verdict["trust_score"]) >= 0.70,
        )
        get_telemetry_store().record(snap)
        roi = compute_roi(snap)

        # TTS spoken brief
        spoken_brief = str(verdict.get("spoken_brief", verdict.get("executive_summary", "")))
        tts_result_data: dict[str, Any] = {
            "fallback": "browser_speech_synthesis",
            "brief_text": spoken_brief,
        }
        if req.voice_mode:
            from engine.voice import VoiceSpeaker
            speaker = VoiceSpeaker()
            tts = await speaker.speak(spoken_brief)
            if tts.audio_base64:
                tts_result_data = {
                    "audio_base64": tts.audio_base64,
                    "mime_type": tts.mime_type,
                    "tts_provider": tts.tts_provider,
                }

        yield _sse("verdict_ready", {
            "severity": verdict["severity"],
            "trust_score": verdict["trust_score"],
            "sla_risk": verdict["sla_risk"],
            "roi": roi,
            "citations": verdict.get("citations", []),
            "executive_summary": verdict["executive_summary"],
            "spoken_brief": spoken_brief,
            "tts": tts_result_data,
        })

    except Exception as exc:
        logger.error("Chat stream error: %s", exc, exc_info=True)
        yield _err(str(exc)[:300])


# ---------------------------------------------------------------------------
# Route
# ---------------------------------------------------------------------------
@router.post("/stream")
@limiter.limit("20/minute")
async def chat_stream(
    request: Request,
    body: ChatStreamRequest,
) -> StreamingResponse:
    """
    Stream a full-pipeline chat response as SSE.

    Events: pii_scrubbed â†’ attachments_ingested â†’ live_data_pulled
            â†’ swarm_progress â†’ verdict_ready
    """
    return StreamingResponse(
        _stream_chat(body),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
