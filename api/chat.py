"""
api/chat.py
-----------
POST /api/chat/stream — real-time SSE streaming chat orchestrator.

Routes every request deterministically through PIIGuard and the shared
InvestigationManager neuro-symbolic pipeline (verifier, reconciler, trust math,
policy gate, and leak check) — NEVER trusting a raw unverified LLM JSON verdict.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Any, AsyncIterator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from api.ratelimit import limiter
from causecall.auth import validate_origin
from causecall.store import get_state_store
from causecall.workflow import run_shared_chat_investigation
from engine.leakcheck import check_customer_reply, sanitize_or_flag
from engine.pii_guard import get_pii_guard
from engine.schemas import PolicyAction
from engine.telemetry import TelemetrySnapshot, compute_roi, get_telemetry_store

logger = logging.getLogger("causecall.api.chat")

router = APIRouter(prefix="/api/chat", tags=["chat"])


class AttachmentItem(BaseModel):
    filename: str
    content_b64: str
    mime_type: str = "application/octet-stream"


class LivePullItem(BaseModel):
    kind: str
    params: dict[str, str]


class ChatStreamRequest(BaseModel):
    message: str
    session_id: str = "default"
    attachments: list[AttachmentItem] = []
    live_pulls: list[LivePullItem] = []
    voice_mode: bool = False


def _sse(event_type: str, data: dict[str, Any]) -> str:
    return f"event: {event_type}\ndata: {json.dumps(data)}\n\n"


def _err(message: str) -> str:
    return _sse("error", {"message": message})


async def _stream_chat(req: ChatStreamRequest) -> AsyncIterator[str]:
    try:
        # 1. Deterministic PII scrub on inbound text
        t0 = time.perf_counter()
        guard = get_pii_guard()
        scrub_result = guard.scrub(req.message)
        pii_ms = int((time.perf_counter() - t0) * 1000)

        yield _sse(
            "pii_scrubbed",
            {
                "masked_count": scrub_result.total_masked,
                "categories": list(scrub_result.entity_counts.keys()),
                "latency_ms": pii_ms,
            },
        )
        clean_message = scrub_result.scrubbed_text

        # 2. Ingest and scrub attachments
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
                        scrubbed_att = guard.scrub(result.scrubbed_content, max_chars=800).scrubbed_text
                        attachment_texts.append(f"[Attachment: {att.filename}] {scrubbed_att}")
                        total_chars += result.char_count
                except Exception as exc:
                    logger.warning("Attachment ingest failed: %s", exc)

            yield _sse(
                "attachments_ingested",
                {
                    "files_count": len(req.attachments),
                    "chars_parsed": total_chars,
                },
            )

        # 3. Bounded SSRF-validated live data pulls
        live_context_items: list[dict[str, Any]] = []
        if req.live_pulls:
            t1 = time.perf_counter()
            from engine.live_connectors import (
                ConnectorError,
                pull_github_issues,
                pull_live_status,
                pull_osv_cves,
            )

            sources: list[str] = []
            for pull in req.live_pulls:
                try:
                    if pull.kind == "github":
                        items = await asyncio.to_thread(pull_github_issues, pull.params.get("owner_repo", ""))
                        live_context_items.extend(items)
                        sources.append(f"github:{pull.params.get('owner_repo', '')}")
                    elif pull.kind == "osv":
                        items = await asyncio.to_thread(
                            pull_osv_cves,
                            pull.params.get("package", ""),
                            pull.params.get("ecosystem", "PyPI"),
                        )
                        live_context_items.extend(items)
                        sources.append(f"osv:{pull.params.get('package', '')}")
                    elif pull.kind == "url":
                        item = await asyncio.to_thread(pull_live_status, pull.params.get("url", ""))
                        live_context_items.append(item)
                        sources.append(pull.params.get("url", ""))
                except ConnectorError as exc:
                    logger.warning("Live pull blocked: %s", exc)
                except Exception as exc:
                    logger.warning("Live pull error: %s", exc)

            live_ms = int((time.perf_counter() - t1) * 1000)
            yield _sse(
                "live_data_pulled",
                {
                    "sources": sources,
                    "item_count": len(live_context_items),
                    "latency_ms": live_ms,
                },
            )

        attachments_summary = "\n".join(attachment_texts)[:600] if attachment_texts else ""
        live_summary = (
            guard.scrub(json.dumps(live_context_items[:3], default=str), max_chars=500).scrubbed_text
            if live_context_items
            else ""
        )

        # 4. Route through shared deterministic InvestigationManager + verifier + trust/policy engine
        yield _sse(
            "swarm_progress",
            {
                "harness": "InvestigationManager + CauseCallWorkflow (verified)",
                "tier_used": "neuro-symbolic",
                "specialists_active": 5,
            },
        )

        report = await run_shared_chat_investigation(
            clean_message=clean_message,
            scenario_id="CUSTOM",
            attachments_summary=attachments_summary,
            live_summary=live_summary,
        )

        # 5. Extract verified verdict, deterministic trust, citations, and leak-checked text
        trust_score = float(report.trust.score)
        severity = report.severity.value
        policy_action = report.trust.policy_action

        # Ensure executive summary is leak-checked & PII-scrubbed
        raw_exec = report.customer_reply_draft if report.leak_check.passed else report.summary
        scrubbed_exec = guard.scrub(raw_exec, max_chars=1500).scrubbed_text
        if not check_customer_reply(scrubbed_exec).passed:
            scrubbed_exec, _ = sanitize_or_flag(scrubbed_exec)

        if policy_action == PolicyAction.ABSTAIN:
            spoken_brief = (
                f"Insufficient verified evidence (trust {trust_score:.2f}); "
                "please provide a transaction ID, timestamp, or error details."
            )
        elif policy_action == PolicyAction.ESCALATE_SECURITY:
            spoken_brief = "Security-sensitive escalation triggered; manual security review required."
        else:
            spoken_brief = (
                f"Verified {severity} {report.ticket_class.value} analysis complete "
                f"(trust {trust_score:.2f}, {report.verified_claims_count} verified citations)."
            )
        spoken_brief = guard.scrub(spoken_brief, max_chars=300).scrubbed_text

        citations = [
            guard.scrub(
                str(c.verification.provenance_key or c.card_id),
                max_chars=160,
            ).scrubbed_text
            for c in report.verified_cards
        ]

        snap = TelemetrySnapshot(
            investigation_id=report.investigation_id,
            ticket_class=report.ticket_class.value,
            trust_score=trust_score,
            verdict=f"{severity}:{policy_action.value}",
            wall_ms=int((time.perf_counter() - t0) * 1000),
            model_calls=int(report.metrics.get("model_calls", 0) or 0),
            tokens_used=int(report.metrics.get("tokens", 0) or 0),
            cost_usd=float(report.metrics.get("cost_usd", 0.0) or 0.0),
            escalation_prevented=(
                policy_action in {PolicyAction.CONCLUDE, PolicyAction.CONCLUDE_WITH_CAVEAT}
                and trust_score >= 0.70
            ),
        )
        get_telemetry_store().record(snap)
        roi = compute_roi(snap)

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

        yield _sse(
            "verdict_ready",
            {
                "investigation_id": report.investigation_id,
                "severity": severity,
                "trust_score": trust_score,
                "trust_band": report.trust.band.value,
                "policy_action": policy_action.value,
                "abstention_reason": (
                    report.trust.rationale if policy_action == PolicyAction.ABSTAIN else None
                ),
                "verified_claims_count": report.verified_claims_count,
                "dropped_claims_count": report.dropped_claims_count,
                "sla_risk": roi["sla_breach_risk"],
                "roi": roi,
                "citations": citations,
                "executive_summary": scrubbed_exec,
                "spoken_brief": spoken_brief,
                "tts": tts_result_data,
            },
        )
    except Exception as exc:
        logger.error("Chat stream error: %s", exc, exc_info=True)
        yield _err(str(exc)[:300])


@router.post("/stream")
@limiter.limit("20/minute")
async def chat_stream(
    request: Request,
    body: ChatStreamRequest,
) -> StreamingResponse:
    """Stream verified neuro-symbolic investigation progress & verdict as SSE (read-only)."""
    validate_origin(request)
    store = getattr(request.app.state, "causecall_store", None) or get_state_store()
    session = None
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
        store.consume_session_quota(session.session_id, turns=1)

    async def _metered_stream() -> AsyncIterator[str]:
        from engine.ai_runtime import bind_session_provider_budget, reset_session_provider_budget

        tok = bind_session_provider_budget(store, session.session_id) if session is not None else None
        try:
            async for chunk in _stream_chat(body):
                yield chunk
        finally:
            if tok is not None:
                reset_session_provider_budget(tok)

    return StreamingResponse(
        _metered_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
