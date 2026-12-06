"""FastAPI WebSocket router for native bidirectional CauseCall Gemini Live voice.

Exposes:
  - WS  /api/voice/live        — authenticated, origin-validated PCM 16kHz/24kHz + control stream
  - GET /api/voice/live/status — non-secret Live availability & audio format metadata

Security & reliability invariants:
  - Strict Origin header allowlist via CAUSECALL_CORS_ORIGINS (never '*')
  - Scoped session validation + server-resolved tenant_id + voice scope/quota check
  - Max WebSocket frame size enforcement (64 KB default) + bounded queues
  - Zero raw audio persistence on disk, DB, or logs
  - PIIGuard scrubbing on all transcripts before audit/event persistence
  - Explicit unredacted audio egress disclosure & synthetic-only notice
  - Clean reconnect recovering persisted incident state & pending proposal without
    rolling back committed operations on disconnect or barge-in
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import time
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Optional

from starlette.websockets import WebSocketState
from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

import engine.audit as audit
from causecall.auth import authenticate_token, validate_websocket_origin
from causecall.contracts import DemoSessionInfo, ProposalRecord, VoiceState
from causecall.ports import StateStore
from causecall.voice_gateway import (
    INPUT_AUDIO_MIME,
    OUTPUT_AUDIO_MIME,
    OUTPUT_SAMPLE_RATE,
    SUPPORTED_VOICE_LANGUAGES,
    GeminiLiveSessionBridge,
    OutboundAudioFrame,
    VoiceToolDeps,
    emit_proposal_readback,
    resolve_live_provider_config,
    scrub_payload,
    scrub_text,
)

logger = logging.getLogger("causecall.api.voice_live")

router = APIRouter(tags=["voice-live"])

DEFAULT_MAX_FRAME_BYTES = 65_536
DEFAULT_VOICE_QUOTA_SECONDS = 600
AUDIO_EGRESS_DISCLOSURE = (
    "Native live audio is streamed unredacted to Google Gemini Live before text "
    "transcript PII redaction. Use synthetic test data only; no raw audio is persisted."
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _max_frame_bytes() -> int:
    try:
        return max(1024, int(os.getenv("CAUSECALL_MAX_VOICE_FRAME_BYTES", str(DEFAULT_MAX_FRAME_BYTES))))
    except ValueError:
        return DEFAULT_MAX_FRAME_BYTES


def _default_voice_quota_seconds() -> int:
    try:
        return max(1, int(os.getenv("DEMO_QUOTA_VOICE_SECONDS", str(DEFAULT_VOICE_QUOTA_SECONDS))))
    except ValueError:
        return DEFAULT_VOICE_QUOTA_SECONDS


# Origin helper delegated to causecall.auth.validate_websocket_origin (no wildcard, same-origin safe).


def _resolve_state_store(app: Any) -> Optional[StateStore]:
    store = getattr(getattr(app, "state", None), "state_store", None)
    if store is not None:
        return store
    try:
        from causecall.store import get_state_store  # type: ignore[import]

        return get_state_store()
    except Exception:
        return None


_ACTIVE_VOICE_SOCKETS: dict[str, WebSocket] = {}


def _resolve_ws_session(websocket: WebSocket, store: Optional[StateStore]) -> Optional[DemoSessionInfo]:
    """Authenticate WebSocket using signed cookie/header/Bearer, with local session_id test fallback."""
    qp = websocket.query_params
    qp_sid = (qp.get("session_id") or "").strip()
    cookie_token = (websocket.cookies.get("causecall_session") or "").strip()
    cookie_sid = (websocket.cookies.get("session_id") or "").strip()
    hdr_token = (websocket.headers.get("x-causecall-session-token") or "").strip()
    hdr_sid = (websocket.headers.get("x-causecall-session") or "").strip()
    auth_hdr = (websocket.headers.get("authorization") or "").strip()
    bearer_token = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""

    signed_candidate = bearer_token or hdr_token or cookie_token
    if signed_candidate and "." in signed_candidate and store is not None:
        try:
            session = authenticate_token(signed_candidate, store)
            if qp_sid and qp_sid != session.session_id:
                return None
            return session
        except Exception:
            return None

    # Local/unit-test compatibility when raw session_id is supplied without signed cookie/token
    is_local = os.getenv("CAUSECALL_MODE", "local").strip().lower() == "local"
    resolver = getattr(websocket.app.state, "voice_session_resolver", None)
    raw_sid = qp_sid or cookie_token or cookie_sid or hdr_sid or bearer_token
    if not raw_sid:
        return None
    if not is_local and not callable(resolver):
        return None
    if store is not None:
        return store.get_session(raw_sid)
    if callable(resolver):
        return resolver(raw_sid)
    return None


def _is_session_expired(session: DemoSessionInfo) -> bool:
    now = datetime.now(timezone.utc)
    try:
        exp = datetime.fromisoformat(session.expires_at.replace("Z", "+00:00"))
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=timezone.utc)
        if now >= exp:
            return True
    except Exception:
        return True
    idle_raw = getattr(session, "idle_expires_at", None)
    if idle_raw:
        try:
            idle_exp = datetime.fromisoformat(idle_raw.replace("Z", "+00:00"))
            if idle_exp.tzinfo is None:
                idle_exp = idle_exp.replace(tzinfo=timezone.utc)
            if now >= idle_exp:
                return True
        except Exception:
            return True
    return False


def _parse_optional_ms(val: Any) -> Optional[int]:
    if val is None or isinstance(val, bool):
        return None
    try:
        ms = int(float(val))
        return ms if ms >= 0 else None
    except (TypeError, ValueError):
        return None


def _session_has_voice_scope(session: DemoSessionInfo) -> bool:
    scopes = {s.lower() for s in (session.scopes or [])}
    if "*" in scopes or "voice" in scopes or "voice:live" in scopes:
        return True
    return session.role == "reviewer" and "readonly" not in scopes


def _load_incident_recovery_context(
    store: Optional[StateStore],
    tenant_id: str,
    incident_id: Optional[str],
) -> tuple[bool, Optional[dict[str, Any]], Optional[ProposalRecord], Optional[str], int]:
    """Load scoped incident, redacted summary context, and active pending proposal.

    Returns (allowed, incident_meta, pending_proposal, context_text, recovered_events_count).
    """
    if not incident_id:
        return True, None, None, None, 0
    if store is None:
        return True, {"incident_id": incident_id, "revision": 1, "status": "DETECTED"}, None, f"Incident {incident_id}", 0

    inc = store.get_incident(tenant_id, incident_id)
    if inc is None:
        return False, None, None, None, 0

    events = store.list_events(tenant_id, incident_id)
    proposals = store.list_proposals(tenant_id, incident_id)
    operations = store.list_operations(tenant_id, incident_id)
    verifications = store.list_verifications(tenant_id, incident_id)
    latest_op = operations[-1] if operations else None
    latest_verif = verifications[-1] if verifications else None

    now = datetime.now(timezone.utc)
    pending_prop: Optional[ProposalRecord] = None
    for prop in reversed(proposals):
        if prop.status == "pending":
            try:
                exp = datetime.fromisoformat(prop.expires_at.replace("Z", "+00:00"))
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if now < exp:
                    pending_prop = prop
                    break
            except Exception:
                continue

    recent_lines: list[str] = []
    for evt in events[-6:]:
        clean_payload = scrub_payload(evt.payload)
        summary_s = scrub_text(json.dumps(clean_payload, default=str), max_chars=240)[0]
        recent_lines.append(f"- seq={evt.seq} {evt.type}: {summary_s}")

    ctx_parts = [
        f"Incident ID: {inc.incident_id} | Title: {scrub_text(inc.title)[0]}",
        f"Status: {inc.status.value} | Revision: {inc.revision} | Severity: {inc.severity.value}",
        f"Trace: {inc.trace_id} | Bad SHA: {inc.bad_sha} | Fixed SHA: {inc.fixed_sha or 'none'} | Active Artifact: {inc.active_artifact_id}",
    ]
    if pending_prop is not None:
        ctx_parts.append(
            f"Pending Proposal: {pending_prop.proposal_id} ({pending_prop.action_kind}, challenge={pending_prop.challenge_id}, rev={pending_prop.action_revision})"
        )
    if latest_op is not None:
        ctx_parts.append(
            f"Latest Operation: {latest_op.operation_id} status={latest_op.status} effects={json.dumps(latest_op.effects, default=str)}"
        )
    if latest_verif is not None:
        ctx_parts.append(
            f"Latest Regression Verification: passed={latest_verif.passed} same_input_verified={latest_verif.same_input_verified} pytest_passed={latest_verif.pytest_passed} verified_at={latest_verif.verified_at}"
        )
    if inc.resolved_at:
        ctx_parts.append(f"Incident Resolved At: {inc.resolved_at}")
    if recent_lines:
        ctx_parts.append("Recent redacted events:\n" + "\n".join(recent_lines))

    meta = {
        "incident_id": inc.incident_id,
        "revision": inc.revision,
        "status": inc.status.value,
        "severity": inc.severity.value,
        "trace_id": inc.trace_id,
        "active_artifact_id": inc.active_artifact_id,
    }
    return True, meta, pending_prop, "\n".join(ctx_parts), len(events)


class VoiceLiveStatusResponse(BaseModel):
    native_live_configured: bool
    mode: str
    model: str
    location: str
    state: str
    reason: Optional[str] = None
    audio_input_mime: str = INPUT_AUDIO_MIME
    audio_output_mime: str = OUTPUT_AUDIO_MIME
    audio_output_sample_rate: int = OUTPUT_SAMPLE_RATE
    max_frame_bytes: int = DEFAULT_MAX_FRAME_BYTES
    default_voice_quota_seconds: int = DEFAULT_VOICE_QUOTA_SECONDS
    supported_languages: list[str] = list(SUPPORTED_VOICE_LANGUAGES)
    synthetic_only: bool = True
    disclosure: str = AUDIO_EGRESS_DISCLOSURE


@router.get("/api/voice/live/status", response_model=VoiceLiveStatusResponse)
async def voice_live_status(request: Request) -> VoiceLiveStatusResponse:
    """Report non-secret Gemini Live configuration and availability status."""
    injected = getattr(request.app.state, "voice_live_client", None) is not None
    store = _resolve_state_store(request.app)
    cfg = resolve_live_provider_config(has_injected_client=injected, store=store)
    voice_quota_sec = _default_voice_quota_seconds()
    if store is not None and hasattr(store, "get_runtime_quota_config"):
        try:
            voice_quota_sec = int(store.get_runtime_quota_config().voice_seconds_per_session_limit)
        except Exception:
            pass
    return VoiceLiveStatusResponse(
        native_live_configured=cfg.configured,
        mode=cfg.mode,
        model=cfg.model,
        location=cfg.location,
        state=VoiceState.READY.value if cfg.configured else VoiceState.UNAVAILABLE.value,
        reason=cfg.reason,
        max_frame_bytes=_max_frame_bytes(),
        default_voice_quota_seconds=voice_quota_sec,
    )


@router.websocket("/api/voice/live")
async def voice_live_ws(websocket: WebSocket) -> None:
    """Bidirectional native audio + control WebSocket bridge."""
    # 1. Strict Origin validation before accepting WebSocket
    origin = websocket.headers.get("origin")
    if not validate_websocket_origin(origin, websocket):
        logger.warning("Rejected voice WS (origin_rejected): origin=%s", origin)
        await websocket.close(code=1008, reason="origin_rejected")
        return

    # 2. Scoped session validation & tenant binding
    store = _resolve_state_store(websocket.app)
    session = _resolve_ws_session(websocket, store)

    if session is None:
        logger.warning("Rejected voice WS (auth_required): missing or invalid signed session")
        await websocket.close(code=1008, reason="auth_required")
        return
    if _is_session_expired(session):
        logger.warning("Rejected voice WS (session_expired): session_id=%s", session.session_id)
        await websocket.close(code=1008, reason="session_expired")
        return

    if not _session_has_voice_scope(session):
        logger.warning("Rejected voice WS (voice_scope_denied): role=%s", session.role)
        await websocket.close(code=1008, reason="voice_scope_denied")
        return

    # Never allow client-supplied tenant_id override
    client_tenant = (websocket.query_params.get("tenant_id") or "").strip()
    if client_tenant and client_tenant != session.tenant_id:
        logger.warning("Rejected voice WS (tenant_mismatch): session_id=%s", session.session_id)
        await websocket.close(code=1008, reason="tenant_mismatch")
        return

    runtime_cfg = None
    if store is not None and hasattr(store, "get_runtime_quota_config"):
        with contextlib.suppress(Exception):
            runtime_cfg = store.get_runtime_quota_config()
    if runtime_cfg is not None and (runtime_cfg.emergency_shutdown or not runtime_cfg.voice_enabled):
        logger.warning("Rejected voice WS (voice_disabled): shutdown=%s voice_enabled=%s", runtime_cfg.emergency_shutdown, runtime_cfg.voice_enabled)
        await websocket.close(code=1008, reason="voice_disabled")
        return

    per_sess_cap = (
        int(runtime_cfg.voice_seconds_per_session_limit)
        if runtime_cfg is not None
        else _default_voice_quota_seconds()
    )
    max_quota = min(session.quota_voice_seconds_remaining, max(0, per_sess_cap - getattr(session, "voice_seconds_used", 0)))
    if session.quota_voice_seconds_remaining <= 0 or max_quota <= 0:
        logger.warning("Rejected voice WS (quota_exceeded): session_id=%s", session.session_id)
        await websocket.close(code=1008, reason="quota_exceeded")
        return

    requested_incident = (websocket.query_params.get("incident_id") or "").strip() or None
    raw_lang = (websocket.query_params.get("language_hint") or "").strip()[:32]
    language_hint = scrub_text(raw_lang, max_chars=32)[0] if raw_lang else None
    allowed_inc, inc_meta, pending_prop, ctx_text, recovered_cnt = _load_incident_recovery_context(
        store, session.tenant_id, requested_incident
    )
    if not allowed_inc:
        logger.warning("Rejected voice WS (incident_not_found): incident_id=%s", requested_incident)
        await websocket.close(code=1008, reason="incident_not_found")
        return

    existing_ws = _ACTIVE_VOICE_SOCKETS.get(session.session_id)
    if existing_ws is not None and existing_ws.client_state == WebSocketState.CONNECTED:
        logger.warning("Rejected voice WS (active_lease_exists): session_id=%s", session.session_id)
        await websocket.close(code=1008, reason="active_lease_exists")
        return

    lease_acquired = False
    if store is not None and hasattr(store, "acquire_voice_lease"):
        try:
            store.acquire_voice_lease(session.session_id, tenant_id=session.tenant_id, ttl_seconds=30)
            lease_acquired = True
        except Exception as exc:
            logger.warning("Rejected voice WS (lease_acquire_failed): %s", exc)
            await websocket.close(code=1008, reason="lease_acquire_failed")
            return

    _ACTIVE_VOICE_SOCKETS[session.session_id] = websocket
    await websocket.accept()

    max_bytes = _max_frame_bytes()
    injected_client = getattr(websocket.app.state, "voice_live_client", None)
    tool_deps = getattr(websocket.app.state, "voice_tool_deps", None)
    if tool_deps is None:
        sandbox_client = getattr(websocket.app.state, "sandbox_client", None)
        tool_deps = VoiceToolDeps(
            state_store=store,
            sandbox_client=sandbox_client,
            workflow=getattr(websocket.app.state, "workflow", None),
            action_service=getattr(websocket.app.state, "action_service", None),
        )
    elif tool_deps.state_store is None and store is not None:
        tool_deps.state_store = store

    pending_rb = emit_proposal_readback(pending_prop) if pending_prop is not None else None
    bridge = GeminiLiveSessionBridge(
        session_id=session.session_id,
        tenant_id=session.tenant_id,
        actor_id=session.actor_id,
        role=session.role,
        incident_id=requested_incident,
        incident_context=ctx_text,
        language_hint=language_hint,
        pending_proposal=pending_rb,
        client=injected_client,
        tool_deps=tool_deps,
        queue_maxsize=512,
    )

    native_active = await bridge.start()
    session_started_mono = time.monotonic()
    last_billed_seconds = 0
    if store is not None:
        try:
            session = store.consume_session_quota(session.session_id, voice_seconds=1)
            last_billed_seconds = 1
        except Exception:
            await bridge.close()
            _ACTIVE_VOICE_SOCKETS.pop(session.session_id, None)
            if lease_acquired and hasattr(store, "release_voice_lease"):
                with contextlib.suppress(Exception):
                    store.release_voice_lease(session.session_id)
            await websocket.close(code=1008)
            return
    inbound_audio_queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=64)

    ready_payload: dict[str, Any] = {
        "type": "session_ready",
        "session_id": session.session_id,
        "stream_id": bridge.stream_id,
        "tenant_id": session.tenant_id,
        "native_live": native_active,
        "state": bridge.state.value,
        "model": bridge.provider_config.model,
        "location": bridge.provider_config.location,
        "turn_generation": bridge.turn_generation,
        "incident_id": inc_meta["incident_id"] if inc_meta else None,
        "incident_revision": inc_meta["revision"] if inc_meta else None,
        "incident_status": inc_meta["status"] if inc_meta else None,
        "pending_proposal": pending_rb,
        "recovered_events_count": recovered_cnt,
        "synthetic_only": True,
        "disclosure": AUDIO_EGRESS_DISCLOSURE,
        "audio_input_mime": INPUT_AUDIO_MIME,
        "audio_output_mime": OUTPUT_AUDIO_MIME,
        "supported_languages": list(SUPPORTED_VOICE_LANGUAGES),
        "language_hint": language_hint,
        "expires_at": session.expires_at,
        "idle_expires_at": getattr(session, "idle_expires_at", None),
        "quota_voice_seconds_remaining": session.quota_voice_seconds_remaining,
        "tool_calls_used": getattr(session, "tool_calls_used", 0),
        "tool_calls_limit": max(
            1,
            int(getattr(session, "tool_calls_limit", 30)) - int(getattr(session, "verification_calls_reserved", 5)),
        ),
        "provider_connect_ms": bridge.latencies_ms.get("provider_connect_ms"),
    }
    await websocket.send_json(ready_payload)
    if pending_rb is not None:
        await websocket.send_json(pending_rb)

    if store is not None and hasattr(store, "append_audit_entry"):
        with contextlib.suppress(Exception):
            store.append_audit_entry(  # type: ignore[attr-defined]
                session.tenant_id,
                requested_incident or session.session_id,
                "voice_live_connected",
                {
                    "session_id": session.session_id,
                    "native_live": native_active,
                    "model": bridge.provider_config.model,
                    "recovered_events": recovered_cnt,
                },
            )

    recorded_utterances: set[str] = set()
    persist_tasks: set[asyncio.Task[Any]] = set()

    def _persist_redacted_transcript_sync(
        role: str,
        clean: str,
        masked: int,
        utterance_id: Optional[str],
        turn_id: Optional[str],
        stream_id: Optional[str],
        target_inc: Optional[str],
        interrupted: bool,
    ) -> None:
        if store is not None and target_inc:
            inc = store.get_incident(session.tenant_id, target_inc)
            if inc is not None:
                with contextlib.suppress(Exception):
                    store.append_event(
                        session.tenant_id,
                        inc.incident_id,
                        "transcript_final",
                        inc.revision,
                        {
                            "role": role,
                            "text": clean,
                            "pii_masked_count": masked,
                            "modality": "voice",
                            "stream_id": stream_id or bridge.stream_id,
                            "turn_id": turn_id,
                            "utterance_id": utterance_id,
                            "state": "interrupted" if interrupted else "final",
                            "interrupted": interrupted,
                        },
                    )
        if store is not None and hasattr(store, "append_audit_entry"):
            with contextlib.suppress(Exception):
                store.append_audit_entry(  # type: ignore[attr-defined]
                    session.tenant_id,
                    target_inc or session.session_id,
                    f"voice_transcript_{role}",
                    {
                        "session_id": session.session_id,
                        "role": role,
                        "utterance_id": utterance_id,
                        "turn_id": turn_id,
                        "interrupted": interrupted,
                        "text": clean[:400],
                        "pii_masked_count": masked,
                    },
                )
        if target_inc:
            with contextlib.suppress(Exception):
                audit.append(
                    target_inc,
                    f"voice_transcript_{role}",
                    {
                        "role": role,
                        "utterance_id": utterance_id,
                        "interrupted": interrupted,
                        "text": clean[:400],
                        "pii_masked_count": masked,
                    },
                )

    def _record_redacted_transcript(
        role: str,
        text: str,
        *,
        utterance_id: Optional[str] = None,
        turn_id: Optional[str] = None,
        stream_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        interrupted: bool = False,
    ) -> None:
        clean, masked = scrub_text(text, max_chars=2000)
        if not clean:
            return
        if utterance_id:
            if utterance_id in recorded_utterances:
                return
            recorded_utterances.add(utterance_id)
        target_inc = incident_id or bridge.incident_id
        task = asyncio.create_task(
            asyncio.to_thread(
                _persist_redacted_transcript_sync,
                role,
                clean,
                masked,
                utterance_id,
                turn_id,
                stream_id,
                target_inc,
                interrupted,
            )
        )
        persist_tasks.add(task)
        task.add_done_callback(lambda t: persist_tasks.discard(t))

    async def _consume_voice_quota() -> tuple[bool, str]:
        nonlocal last_billed_seconds, session
        if not bridge.native_live:
            return True, ""
        if store is not None:
            with contextlib.suppress(Exception):
                latest_sess = store.get_session(session.session_id)
                if latest_sess is not None:
                    session = latest_sess
        if _is_session_expired(session):
            return False, "Session expired."
        if store is not None and hasattr(store, "get_runtime_quota_config"):
            with contextlib.suppress(Exception):
                live_cfg = store.get_runtime_quota_config()
                if live_cfg.emergency_shutdown:
                    return False, "Service temporarily paused by administrator kill switch."
                if not live_cfg.voice_enabled:
                    return False, "Voice mode disabled by administrator."
        elapsed = max(1, int(time.monotonic() - session_started_mono))
        delta = elapsed - last_billed_seconds
        if delta <= 0:
            return True, ""
        last_billed_seconds = elapsed
        if store is not None:
            try:
                updated = store.consume_session_quota(session.session_id, voice_seconds=delta)
                session = updated
                if hasattr(store, "renew_voice_lease") and elapsed % 5 == 0:
                    with contextlib.suppress(Exception):
                        store.renew_voice_lease(session.session_id, ttl_seconds=30)
                if updated.quota_voice_seconds_remaining <= 0:
                    return False, "Voice session quota exhausted."
            except Exception as exc:
                return False, str(exc) or "Voice session quota exhausted."
        elif elapsed >= max_quota:
            return False, "Voice session quota exhausted."
        return True, ""

    async def _sender_loop() -> None:
        while True:
            item = await bridge.outbound_queue.get()
            if item is None:
                break
            if isinstance(item, OutboundAudioFrame):
                # Drop stale audio frames from older turn generations before sending
                if item.turn_generation != bridge.turn_generation:
                    continue
                await websocket.send_bytes(item.data)
            else:
                if item.get("type") == "transcript_final":
                    _record_redacted_transcript(
                        str(item.get("role") or "assistant"),
                        str(item.get("text") or ""),
                        utterance_id=item.get("utterance_id"),
                        turn_id=item.get("turn_id"),
                        stream_id=item.get("stream_id"),
                        incident_id=item.get("incident_id"),
                        interrupted=bool(item.get("interrupted")),
                    )
                await websocket.send_json(item)

    async def _audio_forward_loop() -> None:
        while True:
            pcm = await inbound_audio_queue.get()
            await bridge.send_audio_pcm(pcm)

    async def _quota_loop() -> None:
        while True:
            await asyncio.sleep(1.0)
            ok, reason = await _consume_voice_quota()
            if not ok:
                with contextlib.suppress(Exception):
                    await websocket.send_json({
                        "type": "error",
                        "code": "quota_exceeded",
                        "status": 429,
                        "message": reason or "Voice session quota exhausted.",
                        "retryable": False,
                    })
                with contextlib.suppress(Exception):
                    await bridge.close()
                with contextlib.suppress(Exception):
                    await websocket.close(code=1008)
                break

    sender_task = asyncio.create_task(_sender_loop())
    audio_task = asyncio.create_task(_audio_forward_loop())
    quota_task = asyncio.create_task(_quota_loop())

    try:
        while True:
            msg = await websocket.receive()
            msg_type = msg.get("type")
            if msg_type == "websocket.disconnect":
                break

            raw_bytes = msg.get("bytes")
            if raw_bytes is not None:
                if len(raw_bytes) > max_bytes:
                    await websocket.send_json({
                        "type": "error",
                        "code": "frame_too_large",
                        "status": 413,
                        "message": f"Binary audio frame exceeds {max_bytes} byte limit.",
                        "retryable": False,
                    })
                    await websocket.close(code=1009)
                    break
                if inbound_audio_queue.full():
                    with contextlib.suppress(asyncio.QueueEmpty):
                        inbound_audio_queue.get_nowait()
                with contextlib.suppress(asyncio.QueueFull):
                    inbound_audio_queue.put_nowait(raw_bytes)
                continue

            raw_text = msg.get("text")
            if raw_text is not None:
                if len(raw_text.encode("utf-8")) > max_bytes:
                    await websocket.send_json({
                        "type": "error",
                        "code": "frame_too_large",
                        "status": 413,
                        "message": f"JSON control frame exceeds {max_bytes} byte limit.",
                        "retryable": False,
                    })
                    await websocket.close(code=1009)
                    break

                try:
                    data = json.loads(raw_text)
                except json.JSONDecodeError:
                    await websocket.send_json({
                        "type": "error",
                        "code": "invalid_json",
                        "status": 400,
                        "message": "Malformed JSON frame.",
                        "retryable": False,
                    })
                    continue

                if not isinstance(data, dict):
                    continue
                ctrl_type = str(data.get("type") or "")

                if ctrl_type == "ping":
                    pong_payload: dict[str, Any] = {
                        "type": "pong",
                        "ts": _utc_now(),
                        "ack_ms": int(time.time() * 1000),
                    }
                    sp_end = _parse_optional_ms(data.get("speech_end_ms"))
                    if sp_end is not None:
                        pong_payload["speech_end_ms"] = sp_end
                    await websocket.send_json(pong_payload)
                elif ctrl_type in {"barge_in", "interrupt"}:
                    await bridge.handle_barge_in(
                        reason="client_barge_in",
                        speech_end_ms=_parse_optional_ms(data.get("speech_end_ms")),
                    )
                elif ctrl_type == "audio_end":
                    sp_end = _parse_optional_ms(data.get("speech_end_ms"))
                    await bridge.send_audio_end()
                    if sp_end is not None:
                        await websocket.send_json({
                            "type": "audio_end_ack",
                            "speech_end_ms": sp_end,
                            "ack_ms": int(time.time() * 1000),
                        })
                elif ctrl_type == "session_init":
                    new_inc = str(data.get("incident_id") or "").strip() or None
                    new_lang = str(data.get("language_hint") or "").strip()[:32]
                    if new_lang:
                        bridge.language_hint = scrub_text(new_lang, max_chars=32)[0] or bridge.language_hint
                    ok_inc, meta, prop, ctx, rec_cnt = _load_incident_recovery_context(
                        store, session.tenant_id, new_inc
                    )
                    if not ok_inc:
                        await websocket.send_json({
                            "type": "error",
                            "code": "forbidden_incident",
                            "status": 403,
                            "message": "Incident not found in session tenant scope.",
                            "retryable": False,
                        })
                        continue
                    await bridge.update_context(
                        incident_id=new_inc,
                        incident_context=ctx,
                        language_hint=new_lang or None,
                        pending_proposal=prop.model_dump(mode="json") if prop is not None else None,
                    )
                    if store is not None:
                        with contextlib.suppress(Exception):
                            refreshed = store.get_session(session.session_id)
                            if refreshed is not None:
                                session = refreshed
                    await websocket.send_json({
                        "type": "session_recovered",
                        "stream_id": bridge.stream_id,
                        "native_live": bridge.native_live,
                        "state": bridge.state.value,
                        "incident_id": new_inc,
                        "incident_revision": meta["revision"] if meta else None,
                        "incident_status": meta["status"] if meta else None,
                        "recovered_events_count": rec_cnt,
                        "pending_proposal": bridge.pending_proposal,
                        "language_hint": bridge.language_hint,
                        "tool_calls_used": bridge.tool_calls_used,
                        "tool_calls_limit": bridge.tool_calls_limit,
                        "expires_at": session.expires_at,
                        "idle_expires_at": getattr(session, "idle_expires_at", None),
                        "quota_voice_seconds_remaining": session.quota_voice_seconds_remaining,
                    })
                elif ctrl_type == "text_turn":
                    text_msg = str(data.get("text") or "").strip()
                    if text_msg:
                        if bridge.native_live:
                            await bridge.send_text(text_msg)
                        else:
                            _record_redacted_transcript("user", text_msg)
                            await websocket.send_json({
                                "type": "fallback_notice",
                                "native_live": False,
                                "state": VoiceState.UNAVAILABLE.value,
                                "reason": bridge.provider_config.reason or "Native Gemini Live unavailable; use REST /turns.",
                                "model": bridge.provider_config.model,
                                "fallback_mode": "text_and_stt",
                            })
                elif ctrl_type == "confirm_speech":
                    # CRITICAL SECURITY INVARIANT: Voice NEVER authorizes or executes mutations.
                    # Spoken confirmation only checks challenge phrase alignment and directs the
                    # operator to click the explicit authenticated on-screen Approve button.
                    transcript = str(data.get("transcript") or "")
                    sp_end = _parse_optional_ms(data.get("speech_end_ms"))
                    had_pending = bridge.pending_proposal is not None
                    pending_action_kind = str((bridge.pending_proposal or {}).get("action_kind") or "")
                    visitor_allowed_prop = (
                        session.role == "visitor"
                        and (not pending_action_kind or pending_action_kind == "stage_fixed_artifact")
                    )
                    if session.role not in ("reviewer", "visitor") or (session.role == "visitor" and had_pending and not visitor_allowed_prop):
                        await websocket.send_json({
                            "type": "error",
                            "code": "forbidden_role",
                            "status": 403,
                            "message": "Your session role cannot confirm this external action proposal.",
                            "retryable": False,
                        })
                        continue
                    res = bridge.evaluate_confirmation_speech(transcript, speech_end_ms=sp_end)
                    if not had_pending:
                        no_prop_payload: dict[str, Any] = {
                            "type": "confirmation_result",
                            "accepted": False,
                            "intent": res.intent,
                            "clarification_required": True,
                            "requires_on_screen_approval": False,
                            "executed": False,
                            "reason": res.reason,
                            "transcript": res.scrubbed_transcript,
                            "turn_generation": bridge.turn_generation,
                            "ack_ms": int(time.time() * 1000),
                        }
                        if sp_end is not None:
                            no_prop_payload["speech_end_ms"] = sp_end
                        await websocket.send_json(no_prop_payload)
                    elif res.accepted and store is not None and hasattr(store, "append_audit_entry"):
                        with contextlib.suppress(Exception):
                            store.append_audit_entry(  # type: ignore[attr-defined]
                                session.tenant_id,
                                bridge.incident_id or session.session_id,
                                "voice_confirmation_noted",
                                {
                                    "session_id": session.session_id,
                                    "proposal_id": (bridge.pending_proposal or {}).get("proposal_id"),
                                    "requires_on_screen_approval": True,
                                    "executed": False,
                                },
                            )
    except WebSocketDisconnect:
        pass
    finally:
        if _ACTIVE_VOICE_SOCKETS.get(session.session_id) is websocket:
            _ACTIVE_VOICE_SOCKETS.pop(session.session_id, None)
        if lease_acquired and store is not None and hasattr(store, "release_voice_lease"):
            with contextlib.suppress(Exception):
                store.release_voice_lease(session.session_id)
        with contextlib.suppress(Exception):
            await _consume_voice_quota()
        for t in (audio_task, quota_task):
            if not t.done():
                t.cancel()
        await bridge.close()
        if not sender_task.done():
            with contextlib.suppress(asyncio.TimeoutError, asyncio.CancelledError, Exception):
                await asyncio.wait_for(sender_task, timeout=1.0)
        for t in (sender_task, audio_task, quota_task):
            if not t.done():
                t.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await t
        if persist_tasks:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    asyncio.gather(*list(persist_tasks), return_exceptions=True),
                    timeout=3.0,
                )
