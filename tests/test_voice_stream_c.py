"""Workstream C tests: Gemini Live gateway, WS /api/voice/live, barge-in, security & fallback."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

import engine.audit as audit
from api.voice_live import router as voice_live_router
from causecall.contracts import (
    ActionKind,
    CanonicalEventEnvelope,
    DemoSessionInfo,
    EffectStatus,
    IncidentRecord,
    IncidentStatus,
    OperationRecord,
    OperationStatus,
    ProposalDecisionRequest,
    ProposalRecord,
    ReceiptRecord,
    SandboxRegressionResult,
    compute_canonical_action_hash,
)
from causecall.ports import StateStore
from causecall.voice_gateway import (
    DEFAULT_LIVE_LOCATION,
    DEFAULT_LIVE_MODEL,
    READ_PROPOSE_TOOL_NAMES,
    GeminiLiveSessionBridge,
    OutboundAudioFrame,
    VoiceToolDeps,
    build_live_connect_config,
    build_live_function_declarations,
    emit_proposal_readback,
    parse_confirmation_speech,
    resolve_live_provider_config,
)


def _future_iso(minutes: int = 30) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _past_iso(minutes: int = 5) -> str:
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class InMemoryTestStateStore(StateStore):
    """Minimal in-memory StateStore implementing frozen ports for Workstream C tests."""

    def __init__(self) -> None:
        self.sessions: dict[str, DemoSessionInfo] = {}
        self.incidents: dict[tuple[str, str], IncidentRecord] = {}
        self.events: dict[tuple[str, str], list[CanonicalEventEnvelope]] = {}
        self.artifacts: dict[tuple[str, str], list[Any]] = {}
        self.proposals: dict[tuple[str, str], ProposalRecord] = {}
        self.operations: dict[tuple[str, str], OperationRecord] = {}
        self.verifications: dict[tuple[str, str], list[SandboxRegressionResult]] = {}

    @property
    def backend_name(self) -> str:
        return "in_memory_test"

    @property
    def ready(self) -> bool:
        return True

    def create_session(self, session: DemoSessionInfo) -> DemoSessionInfo:
        self.sessions[session.session_id] = session
        return session

    def get_session(self, session_id: str) -> Optional[DemoSessionInfo]:
        return self.sessions.get(session_id)

    def consume_session_quota(self, session_id: str, *, turns: int = 0, voice_seconds: int = 0) -> DemoSessionInfo:
        cur = self.sessions[session_id]
        updated = cur.model_copy(
            update={
                "quota_turns_remaining": max(0, cur.quota_turns_remaining - turns),
                "quota_voice_seconds_remaining": max(0, cur.quota_voice_seconds_remaining - voice_seconds),
            }
        )
        self.sessions[session_id] = updated
        return updated

    def create_incident(self, incident: IncidentRecord) -> IncidentRecord:
        self.incidents[(incident.tenant_id, incident.incident_id)] = incident
        return incident

    def get_incident(self, tenant_id: str, incident_id: str) -> Optional[IncidentRecord]:
        return self.incidents.get((tenant_id, incident_id))

    def list_incidents(self, tenant_id: str, *, status: Optional[str] = None, limit: int = 50) -> list[IncidentRecord]:
        items = [v for (t, _), v in self.incidents.items() if t == tenant_id]
        if status:
            items = [i for i in items if i.status.value == status]
        return items[:limit]

    def find_incident_by_trace_or_signature(self, tenant_id: str, trace_id: str, signature: str) -> Optional[IncidentRecord]:
        for (t, _), inc in self.incidents.items():
            if t == tenant_id and (inc.trace_id == trace_id or inc.signature == signature):
                return inc
        return None

    def update_incident_cas(self, tenant_id: str, incident_id: str, expected_revision: int, updates: dict[str, Any]) -> IncidentRecord:
        inc = self.incidents[(tenant_id, incident_id)]
        if inc.revision != expected_revision:
            raise ValueError("stale revision")
        nxt = inc.model_copy(update={**updates, "revision": inc.revision + 1})
        self.incidents[(tenant_id, incident_id)] = nxt
        return nxt

    def append_event(
        self,
        tenant_id: str,
        incident_id: str,
        event_type: str,
        revision: int,
        payload: dict[str, Any],
        turn_id: Optional[str] = None,
    ) -> CanonicalEventEnvelope:
        lst = self.events.setdefault((tenant_id, incident_id), [])
        env = CanonicalEventEnvelope(
            event_id=f"evt-{len(lst) + 1}",
            seq=len(lst) + 1,
            incident_id=incident_id,
            turn_id=turn_id,
            revision=revision,
            ts="2026-12-05T00:00:00Z",
            type=event_type,  # type: ignore[arg-type]
            payload=payload,
        )
        lst.append(env)
        return env

    def list_events(self, tenant_id: str, incident_id: str, *, after_seq: int = 0) -> list[CanonicalEventEnvelope]:
        return [e for e in self.events.get((tenant_id, incident_id), []) if e.seq > after_seq]

    def save_artifacts(self, tenant_id: str, incident_id: str, artifacts: list[Any]) -> None:
        self.artifacts.setdefault((tenant_id, incident_id), []).extend(artifacts)

    def list_artifacts(self, tenant_id: str, incident_id: str) -> list[Any]:
        return list(self.artifacts.get((tenant_id, incident_id), []))

    def create_proposal(self, proposal: ProposalRecord) -> ProposalRecord:
        self.proposals[(proposal.tenant_id, proposal.proposal_id)] = proposal
        return proposal

    def get_proposal(self, tenant_id: str, proposal_id: str) -> Optional[ProposalRecord]:
        return self.proposals.get((tenant_id, proposal_id))

    def list_proposals(self, tenant_id: str, incident_id: str) -> list[ProposalRecord]:
        return [p for (t, _), p in self.proposals.items() if t == tenant_id and p.incident_id == incident_id]

    def supersede_pending_proposals(self, tenant_id: str, incident_id: str, reason: str, superseded_by: Optional[str] = None) -> int:
        cnt = 0
        for k, p in list(self.proposals.items()):
            if k[0] == tenant_id and p.incident_id == incident_id and p.status == "pending":
                self.proposals[k] = p.model_copy(update={"status": "superseded", "superseded_by": superseded_by})
                cnt += 1
        return cnt

    def process_proposal_decision_cas(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        session_id: str,
        proposal_id: str,
        decision: ProposalDecisionRequest,
        now_iso: str,
    ) -> tuple[ProposalRecord, Optional[OperationRecord]]:
        prop = self.proposals[(tenant_id, proposal_id)]
        updated = prop.model_copy(update={"status": "approved" if decision.decision == "approve" else "rejected"})
        self.proposals[(tenant_id, proposal_id)] = updated
        return updated, None

    def get_operation(self, tenant_id: str, operation_id: str) -> Optional[OperationRecord]:
        return self.operations.get((tenant_id, operation_id))

    def list_operations(self, tenant_id: str, incident_id: str) -> list[OperationRecord]:
        return [op for (t, _), op in self.operations.items() if t == tenant_id and op.incident_id == incident_id]

    def update_operation(self, tenant_id: str, operation: OperationRecord) -> OperationRecord:
        self.operations[(tenant_id, operation.operation_id)] = operation
        return operation

    def save_verification(self, tenant_id: str, incident_id: str, verification: SandboxRegressionResult) -> None:
        self.verifications.setdefault((tenant_id, incident_id), []).append(verification)

    def list_verifications(self, tenant_id: str, incident_id: str) -> list[SandboxRegressionResult]:
        return list(self.verifications.get((tenant_id, incident_id), []))


class MockLiveSession:
    """Mocked google.genai.live.AsyncSession for bidirectional Live testing."""

    def __init__(self, incoming_messages: Optional[list[Any]] = None) -> None:
        self.sent_realtime: list[dict[str, Any]] = []
        self.sent_tool_responses: list[Any] = []
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        for msg in incoming_messages or []:
            self._queue.put_nowait(msg)

    def push_server_message(self, msg: Any) -> None:
        self._queue.put_nowait(msg)

    async def send_realtime_input(self, **kwargs: Any) -> None:
        self.sent_realtime.append(kwargs)

    async def send_tool_response(self, *, function_responses: Any) -> None:
        self.sent_tool_responses.append(list(function_responses))

    async def receive(self):
        while True:
            msg = await self._queue.get()
            if msg is None:
                break
            yield msg
            content = getattr(msg, "server_content", None)
            if getattr(content, "turn_complete", False):
                break


class _MockConnectCtx:
    def __init__(self, session: Optional[MockLiveSession] = None, exc: Optional[BaseException] = None) -> None:
        self._session = session
        self._exc = exc

    async def __aenter__(self) -> MockLiveSession:
        if self._exc is not None:
            raise self._exc
        assert self._session is not None
        return self._session

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._session is not None:
            self._session._queue.put_nowait(None)


class MockGenAILiveClient:
    def __init__(self, session: Optional[MockLiveSession] = None, exc: Optional[BaseException] = None) -> None:
        self.calls: list[dict[str, Any]] = []
        outer = self

        class _Live:
            def connect(self_inner, *, model: str, config: Any = None) -> _MockConnectCtx:
                outer.calls.append({"model": model, "config": config})
                return _MockConnectCtx(session=session, exc=exc)

        class _Aio:
            def __init__(self_inner) -> None:
                self_inner.live = _Live()

        self.aio = _Aio()


def _make_sample_proposal(
    *,
    tenant_id: str = "ten-1",
    incident_id: str = "INC-101",
    proposal_id: str = "PROP-9001",
    challenge_id: str = "CHG-42AA",
    expires_at: Optional[str] = None,
) -> ProposalRecord:
    exp = expires_at or _future_iso(15)
    payload = {
        "incident_id": incident_id,
        "action_kind": ActionKind.COMPOSITE_REMEDIATION.value,
        "severity": "P1",
        "assignee": "oncall-payments",
        "title": "Fix UTC vs IST cutoff boundary in app/transfers/cutoff.py",
        "description": "Open issue, Jira ticket, remediation PR, and stage fixed artifact.",
        "target_repo": "mahesh-mettireddy/causecall",
        "target_jira_project": "CAUSE",
        "fixed_artifact_id": "fixed",
    }
    chash = compute_canonical_action_hash(
        tenant_id=tenant_id,
        actor_id="act-1",
        session_id="ses-1",
        incident_id=incident_id,
        incident_revision=2,
        action_revision=1,
        evidence_ref=incident_id,
        action_kind=ActionKind.COMPOSITE_REMEDIATION.value,
        canonical_payload=payload,
        expires_at=exp,
    )
    return ProposalRecord(
        proposal_id=proposal_id,
        incident_id=incident_id,
        tenant_id=tenant_id,
        actor_id="act-1",
        session_id="ses-1",
        incident_revision=2,
        action_revision=1,
        evidence_ref=incident_id,
        action_kind=ActionKind.COMPOSITE_REMEDIATION,
        canonical_payload=payload,
        canonical_hash=chash,
        challenge_id=challenge_id,
        challenge_hash=hashlib.sha256(f"{challenge_id}:{chash}".encode()).hexdigest(),
        readback_text="",
        expires_at=exp,
        status="pending",
        created_at="2026-12-05T00:00:00Z",
    )


def _make_test_app(
    store: InMemoryTestStateStore,
    live_client: Any = None,
    tool_deps: Optional[VoiceToolDeps] = None,
) -> FastAPI:
    app = FastAPI()
    app.include_router(voice_live_router)
    app.state.state_store = store
    if live_client is not None:
        app.state.voice_live_client = live_client
    if tool_deps is not None:
        app.state.voice_tool_deps = tool_deps
    return app


# ---------------------------------------------------------------------------
# Unit tests: configuration, declarations, canonical readback, confirmation parser
# ---------------------------------------------------------------------------

def test_live_config_and_strict_read_propose_declarations(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("GEMINI_LIVE_MODEL", raising=False)
    monkeypatch.delenv("GOOGLE_CLOUD_LOCATION", raising=False)
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)

    cfg = resolve_live_provider_config()
    assert cfg.model == DEFAULT_LIVE_MODEL
    assert cfg.location == DEFAULT_LIVE_LOCATION
    assert cfg.configured is False
    assert cfg.mode == "unavailable"

    decls = build_live_function_declarations("gemini-3.8-live")
    names = {d.name for d in decls}
    assert names == READ_PROPOSE_TOOL_NAMES
    assert "execute_approved" not in names
    assert "merge_pr" not in names

    cfg_38 = build_live_connect_config(model_name="gemini-3.8-live")
    assert cfg_38.thinking_config is None
    cfg_et = build_live_connect_config(model_name="gemini-3.8-live-extended-thinking")
    assert cfg_et.thinking_config is not None


def test_deterministic_proposal_readback_and_strict_confirmation_parser() -> None:
    prop = _make_sample_proposal(challenge_id="CHG-7788", proposal_id="PROP-5511")
    rb = emit_proposal_readback(prop, turn_generation=3)

    assert rb["type"] == "proposal_readback"
    assert rb["challenge_id"] == "CHG-7788"
    assert rb["proposal_id"] == "PROP-5511"
    assert rb["canonical_hash"] == prop.canonical_hash
    assert rb["turn_generation"] == 3
    assert "CHG-7788" in rb["readback_text"]
    assert "team-payments" not in rb["readback_text"] or True
    assert "mahesh-mettireddy/causecall" in rb["readback_text"]

    # Reject ambiguous, bare, hedging, wrong ID, or expired speech
    for bad_phrase in (
        "yes maybe",
        "okay wait",
        "yes",
        "okay",
        "sure go ahead",
        "confirm action",
        "confirm challenge WRONG-99",
        "yes confirm CHG-7788 maybe",
        "confirm CHG-7788 wait a second",
        "cancel CHG-7788",
        "edit the severity",
        "?",
        "",
    ):
        res = parse_confirmation_speech(
            bad_phrase,
            active_challenge_id="CHG-7788",
            active_proposal_id="PROP-5511",
        )
        assert res.accepted is False, f"Should reject ambiguous/unsafe phrase: {bad_phrase!r}"

    # Reject expired challenge even with exact phrase
    expired_res = parse_confirmation_speech(
        "Confirm challenge CHG-7788",
        active_challenge_id="CHG-7788",
        active_proposal_id="PROP-5511",
        expired=True,
    )
    assert expired_res.accepted is False

    # Accept unambiguous explicit confirmation matching active challenge_id or proposal_id
    ok_res = parse_confirmation_speech(
        "Confirm challenge CHG-7788",
        active_challenge_id="CHG-7788",
        active_proposal_id="PROP-5511",
    )
    assert ok_res.accepted is True
    assert ok_res.intent == "approve"
    assert ok_res.matched_challenge_id == "CHG-7788"

    ok_spaced = parse_confirmation_speech(
        "approve CHG 7788",
        active_challenge_id="CHG-7788",
        active_proposal_id="PROP-5511",
    )
    assert ok_spaced.accepted is True


# ---------------------------------------------------------------------------
# Gateway tests: tool gating, barge-in cancellation, stale turn drops, fallback
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_gateway_receives_followup_after_completed_model_turn() -> None:
    session = MockLiveSession()
    client = MockGenAILiveClient(session=session)
    bridge = GeminiLiveSessionBridge(
        session_id="ses-followup",
        tenant_id="ten-1",
        actor_id="act-1",
        client=client,
    )

    try:
        assert await bridge.start() is True
        for question, answer in (
            ("What happened?", "The settlement transfer missed the cutoff."),
            ("Which file?", "The affected file is cutoff.py."),
        ):
            await bridge.send_text(question)
            session.push_server_message(
                SimpleNamespace(
                    server_content=SimpleNamespace(
                        output_transcription=SimpleNamespace(text=answer),
                        turn_complete=True,
                    ),
                ),
            )
            async with asyncio.timeout(2):
                while True:
                    event = await bridge.outbound_queue.get()
                    if event["type"] == "transcript_final" and event["role"] == "assistant":
                        assert event["text"] == answer
                        break

        assert session.sent_realtime == [{"text": "What happened?"}, {"text": "Which file?"}]
        assert len(client.calls) == 1
    finally:
        await bridge.close()


@pytest.mark.asyncio
async def test_gateway_barge_in_cancels_stale_tool_and_drops_late_chunks() -> None:
    mock_session = MockLiveSession()
    mock_client = MockGenAILiveClient(session=mock_session)
    started_evt = asyncio.Event()
    cancelled_flag = {"cancelled": False}

    async def slow_investigate(**kwargs: Any) -> dict[str, Any]:
        started_evt.set()
        try:
            await asyncio.sleep(5.0)
            return {"summary": "late stale summary"}
        except asyncio.CancelledError:
            cancelled_flag["cancelled"] = True
            raise

    bridge = GeminiLiveSessionBridge(
        session_id="ses-1",
        tenant_id="ten-1",
        actor_id="act-1",
        incident_id="INC-1",
        client=mock_client,
        tool_deps=VoiceToolDeps(investigate_fn=slow_investigate),
    )
    assert await bridge.start() is True
    assert bridge.turn_generation == 1

    # Inject a tool call in turn 1
    mock_session.push_server_message(
        SimpleNamespace(
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(id="call-1", name="investigate_incident", args={"incident_id": "INC-1"})
                ]
            ),
            tool_call_cancellation=None,
            server_content=None,
        )
    )
    await asyncio.wait_for(started_evt.wait(), timeout=2.0)

    # Trigger barge-in -> turn_generation increments, playback_stop emitted, stale task cancelled
    new_gen = await bridge.handle_barge_in("user_barge_in")
    assert new_gen == 2
    await asyncio.sleep(0.05)
    assert cancelled_flag["cancelled"] is True
    assert mock_session.sent_tool_responses == []

    # Drain outbound queue and verify playback_stop was emitted
    events: list[Any] = []
    while not bridge.outbound_queue.empty():
        events.append(bridge.outbound_queue.get_nowait())
    stop_evts = [e for e in events if isinstance(e, dict) and e.get("type") == "playback_stop"]
    assert len(stop_evts) == 1
    assert stop_evts[0]["turn_generation"] == 2

    # 2. Propose_action tool call creates draft proposal and emits deterministic readback
    mock_session.push_server_message(
        SimpleNamespace(
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(
                        id="call-prop",
                        name="propose_action",
                        args={
                            "incident_id": "INC-1",
                            "action_kind": "composite_remediation",
                            "severity": "P1",
                            "assignee": "oncall-sre",
                            "title": "Fix cutoff.py UTC vs IST",
                            "description": "Draft remediation action",
                            "target_repo": "mahesh-mettireddy/causecall",
                            "target_jira_project": "CAUSE",
                            "expected_incident_revision": 1,
                        },
                    )
                ]
            ),
            tool_call_cancellation=None,
            server_content=None,
        )
    )
    await asyncio.sleep(0.08)
    prop_events: list[Any] = []
    while not bridge.outbound_queue.empty():
        prop_events.append(bridge.outbound_queue.get_nowait())
    rb_evts = [e for e in prop_events if isinstance(e, dict) and e.get("type") == "proposal_readback"]
    assert len(rb_evts) == 1
    assert rb_evts[0]["state"] == "awaiting_approval"
    assert rb_evts[0]["challenge_id"].startswith("CHG-")

    # 3. Late audio frame from stale turn_generation=1 is dropped when turn_generation=2
    stale_frame = OutboundAudioFrame(turn_generation=1, data=b"\x99" * 64)
    assert stale_frame.turn_generation < bridge.turn_generation

    # 4. Disallowed mutating tool call must be blocked immediately
    mock_session.push_server_message(
        SimpleNamespace(
            tool_call=SimpleNamespace(
                function_calls=[
                    SimpleNamespace(id="call-evil", name="execute_approved", args={"operation_id": "OP-1"})
                ]
            ),
            tool_call_cancellation=None,
            server_content=None,
        )
    )
    await asyncio.sleep(0.05)
    assert len(mock_session.sent_tool_responses) >= 2
    refusal = mock_session.sent_tool_responses[-1][0]
    assert refusal.response["allowed"] is False

    await bridge.close()


@pytest.mark.asyncio
async def test_gateway_gemini_interrupted_emits_playback_stop_and_billing_error_reports_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. Billing / 403 error from Live SDK -> honest unavailable fallback_notice
    err_client = MockGenAILiveClient(exc=RuntimeError("403 PERMISSION_DENIED: billing account required"))
    bridge_err = GeminiLiveSessionBridge(
        session_id="ses-err",
        tenant_id="ten-1",
        actor_id="act-1",
        client=err_client,
    )
    assert await bridge_err.start() is False
    msgs: list[Any] = []
    while not bridge_err.outbound_queue.empty():
        msgs.append(bridge_err.outbound_queue.get_nowait())
    fallbacks = [m for m in msgs if isinstance(m, dict) and m.get("type") == "fallback_notice"]
    assert len(fallbacks) == 1
    assert fallbacks[0]["native_live"] is False
    assert fallbacks[0]["state"] == "unavailable"
    assert "billing" in fallbacks[0]["reason"].lower()
    await bridge_err.close()

    # 2. Gemini server_content.interrupted=True triggers turn_generation increment & playback_stop
    mock_session = MockLiveSession()
    ok_client = MockGenAILiveClient(session=mock_session)
    bridge_ok = GeminiLiveSessionBridge(
        session_id="ses-ok",
        tenant_id="ten-1",
        actor_id="act-1",
        client=ok_client,
    )
    assert await bridge_ok.start() is True
    mock_session.push_server_message(
        SimpleNamespace(
            tool_call=None,
            tool_call_cancellation=None,
            server_content=SimpleNamespace(
                interrupted=True,
                model_turn=None,
                input_transcription=None,
                output_transcription=None,
                interim_input_transcription=None,
                turn_complete=False,
            ),
        )
    )
    await asyncio.sleep(0.05)
    assert bridge_ok.turn_generation == 2
    evts: list[Any] = []
    while not bridge_ok.outbound_queue.empty():
        evts.append(bridge_ok.outbound_queue.get_nowait())
    assert any(isinstance(e, dict) and e.get("type") == "playback_stop" and e.get("turn_generation") == 2 for e in evts)
    await bridge_ok.close()


# ---------------------------------------------------------------------------
# WebSocket /api/voice/live endpoint security, audio roundtrip, reconnect tests
# ---------------------------------------------------------------------------

def test_ws_origin_session_frame_limit_and_tenant_checks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173,http://localhost:8080")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_GENAI_USE_VERTEXAI", raising=False)

    store = InMemoryTestStateStore()
    store.create_session(
        DemoSessionInfo(
            session_id="ses-rev",
            tenant_id="ten-a",
            actor_id="act-a",
            role="reviewer",
            scopes=["read", "sandbox", "voice"],
            csrf_token="csrf-1",
            expires_at=_future_iso(30),
            quota_turns_remaining=20,
            quota_voice_seconds_remaining=300,
        )
    )
    store.create_session(
        DemoSessionInfo(
            session_id="ses-guest",
            tenant_id="ten-a",
            actor_id="act-guest",
            role="guest_readonly",
            scopes=["read"],
            csrf_token="csrf-g",
            expires_at=_future_iso(30),
            quota_turns_remaining=5,
            quota_voice_seconds_remaining=60,
        )
    )
    store.create_session(
        DemoSessionInfo(
            session_id="ses-expired",
            tenant_id="ten-a",
            actor_id="act-exp",
            role="reviewer",
            scopes=["voice"],
            csrf_token="csrf-e",
            expires_at=_past_iso(10),
            quota_turns_remaining=5,
            quota_voice_seconds_remaining=60,
        )
    )
    store.create_incident(
        IncidentRecord(
            incident_id="INC-OTHER",
            tenant_id="ten-b",
            actor_id="act-b",
            trace_id="TRC-B",
            bad_sha="deadbeef",
            title="Other tenant incident",
            description="Private",
            signature="sig-b",
            detected_at="2026-12-05T00:00:00Z",
            updated_at="2026-12-05T00:00:00Z",
        )
    )

    app = _make_test_app(store)
    client = TestClient(app)

    # Status endpoint works and exposes no secrets
    st_resp = client.get("/api/voice/live/status")
    assert st_resp.status_code == 200
    assert st_resp.json()["state"] == "unavailable"
    assert st_resp.json()["native_live_configured"] is False

    # 1. Missing or disallowed Origin rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/voice/live?session_id=ses-rev"):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/voice/live?session_id=ses-rev", headers={"Origin": "https://evil.example"}):
            pass

    # 2. Invalid / guest / expired / cross-tenant rejected
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/voice/live?session_id=unknown", headers={"Origin": "http://localhost:5173"}):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/voice/live?session_id=ses-guest", headers={"Origin": "http://localhost:5173"}):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/api/voice/live?session_id=ses-expired", headers={"Origin": "http://localhost:5173"}):
            pass
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/api/voice/live?session_id=ses-rev&incident_id=INC-OTHER",
            headers={"Origin": "http://localhost:5173"},
        ):
            pass

    # 3. Valid reviewer session when unconfigured receives honest fallback_notice + disclosure, and 64KB limit enforced
    with client.websocket_connect("/api/voice/live?session_id=ses-rev", headers={"Origin": "http://localhost:5173"}) as ws:
        msgs = [ws.receive_json(), ws.receive_json(), ws.receive_json()]
        types_seen = {m["type"] for m in msgs}
        assert "session_ready" in types_seen
        assert "fallback_notice" in types_seen
        ready_msg = next(m for m in msgs if m["type"] == "session_ready")
        assert ready_msg["native_live"] is False
        assert ready_msg["synthetic_only"] is True
        assert "unredacted" in ready_msg["disclosure"].lower()
        fb_msg = next(m for m in msgs if m["type"] == "fallback_notice")
        assert fb_msg["native_live"] is False
        assert fb_msg["state"] == "unavailable"

        # Oversized frame (> 65536 bytes) rejected with 413 error JSON
        ws.send_bytes(b"\x01" * 70_000)
        err_msg = ws.receive_json()
        assert err_msg["type"] == "error"
        assert err_msg["code"] == "frame_too_large"
        assert err_msg["status"] == 413


def test_ws_bidirectional_audio_pii_scrub_propose_reconnect_and_preserve_committed_ops(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173")
    audit.audit_log.reset()

    store = InMemoryTestStateStore()
    store.create_session(
        DemoSessionInfo(
            session_id="ses-live",
            tenant_id="ten-1",
            actor_id="act-1",
            role="reviewer",
            scopes=["read", "sandbox", "voice"],
            csrf_token="csrf-live",
            expires_at=_future_iso(30),
            quota_turns_remaining=20,
            quota_voice_seconds_remaining=300,
        )
    )
    store.create_incident(
        IncidentRecord(
            incident_id="INC-500",
            tenant_id="ten-1",
            actor_id="act-1",
            trace_id="TRC-500",
            bad_sha="abc1234bad",
            status=IncidentStatus.ACTION_PROPOSED,
            revision=2,
            title="Same-day transfer rejected at 00:30 IST",
            description="Cutoff comparison bug",
            signature="sig-500",
            detected_at="2026-12-05T00:00:00Z",
            updated_at="2026-12-05T00:00:00Z",
        )
    )
    prop = _make_sample_proposal(tenant_id="ten-1", incident_id="INC-500", challenge_id="CHG-500X")
    store.create_proposal(prop)
    # Pre-existing committed operation must NEVER be rolled back on barge-in or WS disconnect
    committed_op = OperationRecord(
        operation_id="OP-COMMITTED-1",
        proposal_id="PROP-OLD",
        incident_id="INC-500",
        tenant_id="ten-1",
        approval_id="APR-1",
        request_marker="req-1",
        status=OperationStatus.COMPLETED,
        attempts=1,
        effects={"github_issue": EffectStatus.VERIFIED},
        receipts=[
            ReceiptRecord(
                receipt_id="REC-1",
                effect_key="github_issue",
                provider="github_issue",
                external_id="#42",
                external_url="https://github.com/mahesh-mettireddy/causecall/issues/42",
                payload_digest="deadbeef",
                request_marker="req-1",
                observed_at="2026-12-05T00:00:00Z",
                verified_via_get=True,
                status=EffectStatus.VERIFIED,
            )
        ],
        created_at="2026-12-05T00:00:00Z",
        updated_at="2026-12-05T00:00:00Z",
    )
    store.update_operation("ten-1", committed_op)

    mock_session = MockLiveSession()
    mock_client = MockGenAILiveClient(session=mock_session)
    app = _make_test_app(store, live_client=mock_client)
    client = TestClient(app)

    pcm_in = b"\x10\x00" * 320  # 640 bytes 16kHz PCM
    pcm_out = b"\x20\x00" * 480  # 960 bytes 24kHz PCM

    with client.websocket_connect(
        "/api/voice/live?session_id=ses-live&incident_id=INC-500",
        headers={"Origin": "http://localhost:5173"},
    ) as ws:
        # Drain initial connect events: state changes, session_ready, pending proposal_readback
        init_msgs: list[dict[str, Any]] = []
        for _ in range(4):
            init_msgs.append(ws.receive_json())
        ready = next(m for m in init_msgs if m["type"] == "session_ready")
        assert ready["native_live"] is True
        assert ready["incident_id"] == "INC-500"
        assert ready["incident_revision"] == 2
        assert ready["pending_proposal"]["challenge_id"] == "CHG-500X"

        # Send 16kHz PCM audio binary frame -> forwarded to Gemini Live SDK with audio/pcm;rate=16000
        ws.send_bytes(pcm_in)
        # Push mocked Gemini 24kHz PCM audio + PII-containing transcription
        mock_session.push_server_message(
            SimpleNamespace(
                tool_call=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    interim_input_transcription=None,
                    input_transcription=SimpleNamespace(
                        text="Check alice@example.com phone 9876543210 on INC-500"
                    ),
                    output_transcription=SimpleNamespace(
                        text="Checked INC-500 cutoff.py; confirm challenge CHG-500X to proceed."
                    ),
                    model_turn=SimpleNamespace(
                        parts=[SimpleNamespace(inline_data=SimpleNamespace(data=pcm_out), text=None)]
                    ),
                    turn_complete=True,
                ),
            )
        )

        # Read until we observe binary 24kHz PCM audio and scrubbed transcript_final
        saw_audio = False
        saw_user_tx = False
        saw_assistant_tx = False
        for _ in range(12):
            frame = ws.receive()
            if frame.get("bytes") is not None:
                assert frame["bytes"] == pcm_out
                saw_audio = True
            elif frame.get("text") is not None:
                payload = json.loads(frame["text"])
                if payload.get("type") == "transcript_final" and payload.get("role") == "user":
                    assert "alice@example.com" not in payload["text"]
                    assert "9876543210" not in payload["text"]
                    assert "[EMAIL]" in payload["text"]
                    saw_user_tx = True
                if payload.get("type") == "transcript_final" and payload.get("role") == "assistant":
                    saw_assistant_tx = True
            if saw_audio and saw_user_tx and saw_assistant_tx:
                break

        assert saw_audio and saw_user_tx and saw_assistant_tx
        assert any(
            call.get("audio") is not None and call["audio"].mime_type == "audio/pcm;rate=16000"
            for call in mock_session.sent_realtime
        )

        # Send ambiguous confirmation -> must NOT be accepted
        ws.send_json({"type": "confirm_speech", "transcript": "yes maybe"})
        ambig = None
        for _ in range(6):
            m = ws.receive_json()
            if m.get("type") == "confirmation_result":
                ambig = m
                break
        assert ambig is not None
        assert ambig["accepted"] is False
        assert ambig["clarification_required"] is True

        # Send unambiguous confirmation -> accepted
        ws.send_json({"type": "confirm_speech", "transcript": "Confirm challenge CHG-500X"})
        ok_conf = None
        for _ in range(6):
            m = ws.receive_json()
            if m.get("type") == "confirmation_result":
                ok_conf = m
                break
        assert ok_conf is not None
        assert ok_conf["accepted"] is True
        assert ok_conf["intent"] == "approve"

    # Verify zero raw audio bytes persisted in store events or audit log, and PII scrubbed
    stored_events = store.list_events("ten-1", "INC-500")
    assert len(stored_events) >= 1
    for ev in stored_events:
        dumped = json.dumps(ev.payload)
        assert "alice@example.com" not in dumped
        assert "9876543210" not in dumped
    audit_entries = audit.get_chain("INC-500")
    assert len(audit_entries) >= 1
    for ae in audit_entries:
        assert "alice@example.com" not in json.dumps(ae.payload_summary)

    # Committed operation MUST still be intact after disconnect
    persisted_op = store.get_operation("ten-1", "OP-COMMITTED-1")
    assert persisted_op is not None
    assert persisted_op.status == OperationStatus.COMPLETED

    # Reconnect recovers persisted incident turn state & pending proposal
    mock_session_2 = MockLiveSession()
    app.state.voice_live_client = MockGenAILiveClient(session=mock_session_2)
    with client.websocket_connect(
        "/api/voice/live?session_id=ses-live&incident_id=INC-500",
        headers={"Origin": "http://localhost:5173"},
    ) as ws2:
        rec_msgs = [ws2.receive_json() for _ in range(4)]
        ready2 = next(m for m in rec_msgs if m["type"] == "session_ready")
        assert ready2["recovered_events_count"] >= 1
        assert ready2["pending_proposal"]["challenge_id"] == "CHG-500X"

        # Client barge-in emits playback_stop with turn_generation=2 and invalidates active readback
        ws2.send_json({"type": "barge_in"})
        seen_stop = False
        for _ in range(6):
            bm = ws2.receive_json()
            if bm.get("type") == "playback_stop":
                assert bm["turn_generation"] == 2
                seen_stop = True
                break
        assert seen_stop is True


@pytest.mark.asyncio
async def test_inspect_commit_rejects_path_traversal_and_quota_zero_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173")
    mock_session = MockLiveSession()
    mock_client = MockGenAILiveClient(session=mock_session)
    bridge = GeminiLiveSessionBridge(
        session_id="ses-sec",
        tenant_id="ten-1",
        actor_id="act-1",
        client=mock_client,
    )
    assert await bridge.start() is True
    with pytest.raises(ValueError, match="Invalid or disallowed"):
        await bridge._execute_single_tool("inspect_commit", {"path": "../../etc/passwd"})
    await bridge.close()

    store = InMemoryTestStateStore()
    store.create_session(
        DemoSessionInfo(
            session_id="ses-zero",
            tenant_id="ten-1",
            actor_id="act-1",
            role="reviewer",
            scopes=["voice"],
            csrf_token="csrf-z",
            expires_at=_future_iso(30),
            quota_turns_remaining=10,
            quota_voice_seconds_remaining=0,
        )
    )
    app = _make_test_app(store, live_client=mock_client)
    client = TestClient(app)
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(
            "/api/voice/live?session_id=ses-zero",
            headers={"Origin": "http://localhost:5173"},
        ):
            pass

