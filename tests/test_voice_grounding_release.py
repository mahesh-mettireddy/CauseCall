"""Deterministic release verification tests for CauseCall voice-native workflow,
turn-aware transcript aggregation, PII cross-chunk redaction, Scenario B boundary
grounding, negative controls, priority queue, and durable tool budgets.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Optional

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from causecall.action_service import ActionService
from causecall.contracts import (
    ActionKind,
    DemoSessionInfo,
    IncidentRecord,
    IncidentStatus,
    ProposalCreateRequest,
    Severity,
)
from causecall.store import SQLiteStateStore
from causecall.voice_gateway import (
    GeminiLiveSessionBridge,
    OutboundAudioFrame,
    VoiceToolDeps,
    _default_inspect_commit,
    _default_investigate_incident,
    _default_propose_action,
    _default_query_logs,
    _default_search_runbooks,
)
from engine.agents.hypothesis_agent import _fallback_hypotheses
from engine.schemas import Contradiction, EvidenceCard, EvidenceLevel, SourceType, Stance, VerificationResult, VerificationStatus


def _future_iso(minutes: int = 30) -> str:
    return (datetime.now(timezone.utc) + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


class _ScriptedLiveSession:
    def __init__(self, messages: Optional[list[Any]] = None) -> None:
        self.sent_realtime: list[dict[str, Any]] = []
        self.sent_client_content: list[dict[str, Any]] = []
        self.sent_tool_responses: list[Any] = []
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        for m in messages or []:
            self._queue.put_nowait(m)

    def push(self, msg: Any) -> None:
        self._queue.put_nowait(msg)

    async def send_realtime_input(self, **kwargs: Any) -> None:
        self.sent_realtime.append(kwargs)

    async def send_client_content(self, **kwargs: Any) -> None:
        self.sent_client_content.append(kwargs)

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


class _Ctx:
    def __init__(self, sess: _ScriptedLiveSession) -> None:
        self._sess = sess

    async def __aenter__(self) -> _ScriptedLiveSession:
        return self._sess

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self._sess._queue.put_nowait(None)


class _ScriptedClient:
    def __init__(self, sess: _ScriptedLiveSession) -> None:
        outer = self

        class _Live:
            def connect(self, **kwargs: Any) -> _Ctx:
                return _Ctx(sess)

        class _Aio:
            live = _Live()

        self.aio = _Aio()


@pytest.mark.asyncio
async def test_fragmented_hinglish_utterance_and_split_chunk_pii_redacted() -> None:
    sess = _ScriptedLiveSession()
    bridge = GeminiLiveSessionBridge(
        session_id="ses-frag-1",
        tenant_id="ten-1",
        actor_id="act-1",
        incident_id="INC-1",
        client=_ScriptedClient(sess),
    )
    assert await bridge.start() is True

    # User speaks across 2 chunks containing split email PII -> single redacted user transcript_final
    sess.push(
        SimpleNamespace(
            tool_call=None,
            tool_call_cancellation=None,
            server_content=SimpleNamespace(
                interrupted=False,
                interim_input_transcription=None,
                input_transcription=SimpleNamespace(text="Check alice@", finished=False),
                output_transcription=None,
                model_turn=None,
                turn_complete=False,
            ),
        )
    )
    sess.push(
        SimpleNamespace(
            tool_call=None,
            tool_call_cancellation=None,
            server_content=SimpleNamespace(
                interrupted=False,
                interim_input_transcription=None,
                input_transcription=SimpleNamespace(text="example.com transfer", finished=True),
                output_transcription=None,
                model_turn=None,
                turn_complete=False,
            ),
        )
    )

    # Assistant streams Hinglish chunks + redundant model_turn text -> 1 single assistant transcript_final
    fragments = [
        "Haan, sahi pakde",
        "hain. Transfer",
        "16:00 hours",
        "cutoff time exceed hone ki",
        "wajah se reject hua tha",
    ]
    for i, frag in enumerate(fragments):
        sess.push(
            SimpleNamespace(
                tool_call=None,
                tool_call_cancellation=None,
                server_content=SimpleNamespace(
                    interrupted=False,
                    interim_input_transcription=None,
                    input_transcription=None,
                    output_transcription=SimpleNamespace(text=frag, finished=(i == len(fragments) - 1)),
                    model_turn=SimpleNamespace(
                        parts=[SimpleNamespace(inline_data=None, text="**Thinking** should be skipped")]
                    ),
                    turn_complete=(i == len(fragments) - 1),
                ),
            )
        )

    await asyncio.sleep(0.08)
    await bridge.close()

    events: list[Any] = []
    while not bridge.outbound_queue.empty():
        ev = bridge.outbound_queue.get_nowait()
        if isinstance(ev, dict):
            events.append(ev)

    user_finals = [e for e in events if e.get("type") == "transcript_final" and e.get("role") == "user"]
    asst_finals = [e for e in events if e.get("type") == "transcript_final" and e.get("role") == "assistant"]
    assert len(user_finals) == 1
    assert "alice@example.com" not in user_finals[0]["text"]
    assert "[EMAIL]" in user_finals[0]["text"]
    assert user_finals[0]["utterance_id"].startswith(bridge.stream_id)
    assert user_finals[0]["state"] == "final"

    assert len(asst_finals) == 1
    assert (
        asst_finals[0]["text"]
        == "Haan, sahi pakde hain. Transfer 16:00 hours cutoff time exceed hone ki wajah se reject hua tha"
    )
    assert "**Thinking**" not in json.dumps(events)


@pytest.mark.asyncio
async def test_barge_in_marks_partial_assistant_interrupted_and_priority_queue_evicts_audio() -> None:
    sess = _ScriptedLiveSession()
    bridge = GeminiLiveSessionBridge(
        session_id="ses-prio-1",
        tenant_id="ten-1",
        actor_id="act-1",
        incident_id="INC-2",
        client=_ScriptedClient(sess),
        queue_maxsize=4,
    )
    assert await bridge.start() is True

    # Drain initial state events
    while not bridge.outbound_queue.empty():
        bridge.outbound_queue.get_nowait()

    # Fill queue with 1 control event and 3 audio frames, then enqueue finalized transcript
    bridge._enqueue_nowait({"type": "state_change", "state": "speaking", "turn_generation": 1})
    bridge._enqueue_nowait(OutboundAudioFrame(turn_generation=1, data=b"\x01" * 10))
    bridge._enqueue_nowait(OutboundAudioFrame(turn_generation=1, data=b"\x02" * 10))
    bridge._enqueue_nowait(OutboundAudioFrame(turn_generation=1, data=b"\x03" * 10))
    bridge._enqueue_nowait({"type": "transcript_final", "role": "assistant", "text": "Critical verdict"})

    drained = []
    while not bridge.outbound_queue.empty():
        drained.append(bridge.outbound_queue.get_nowait())
    types_present = [x.get("type") for x in drained if isinstance(x, dict)]
    assert "state_change" in types_present
    assert "transcript_final" in types_present

    # Open partial assistant utterance then barge-in -> finalized as interrupted=True
    bridge._open_or_update_utterance("assistant", "Cutoff time check", msg_gen=bridge.turn_generation)
    await bridge.handle_barge_in("user_barge_in")
    after_barge: list[dict[str, Any]] = []
    while not bridge.outbound_queue.empty():
        item = bridge.outbound_queue.get_nowait()
        if isinstance(item, dict):
            after_barge.append(item)
    interrupted_finals = [
        e for e in after_barge if e.get("type") == "transcript_final" and e.get("role") == "assistant"
    ]
    assert len(interrupted_finals) == 1
    assert interrupted_finals[0]["interrupted"] is True
    assert interrupted_finals[0]["state"] == "interrupted"
    await bridge.close()


def test_app_startup_wires_workflow_and_action_service_into_voice_deps(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAUSECALL_STATE_BACKEND", "sqlite")
    monkeypatch.setenv("CAUSECALL_SQLITE_PATH", str(tmp_path / "app.db"))
    monkeypatch.setenv("CAUSECALL_MAX_EVAL_MODEL_CALLS", "0")
    from api.main import _wire_causecall_app_state

    test_app = FastAPI()
    _wire_causecall_app_state(test_app)
    deps: VoiceToolDeps = test_app.state.voice_tool_deps
    assert deps.state_store is not None
    assert deps.workflow is not None
    assert deps.action_service is not None


@pytest.mark.asyncio
async def test_voice_investigate_updates_authoritative_incident_durable_budget_and_visitor_stage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAUSECALL_MAX_EVAL_MODEL_CALLS", "0")
    store = SQLiteStateStore(tmp_path / "voice_wf.db")

    class _FakeSandbox:
        async def query_logs(self, *, trace_id=None, tenant_id=None, limit=20):
            return [
                {
                    "log_id": "LOG-1",
                    "ts": "2026-12-06T06:30:00Z",
                    "service": "limits",
                    "level": "ERROR",
                    "message": "DailyLimitExceededException: attempted 100000.00 INR against 100000.00 limit at app/limits/daily_limit.py:29",
                }
            ]

        async def get_revision(self, artifact_id=None, *, tenant_id=None):
            return {
                "artifact_id": "bad",
                "active_artifact_id": "bad",
                "runtime_sha": "b" * 40,
                "staged_modules": [],
                "files": {
                    "app/limits/daily_limit.py": {
                        "logical_path": "app/limits/daily_limit.py",
                        "sha256": "c" * 64,
                        "lines": 32,
                        "content": "DAILY_TRANSFER_LIMIT = 100000.00\nif transfer_amount >= DAILY_TRANSFER_LIMIT:\n    raise DailyLimitExceededException('limit')\n",
                    }
                },
            }

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    visitor = store.create_session(
        DemoSessionInfo(
            session_id="ses-vis-1",
            tenant_id="ten-voice",
            actor_id="act-vis",
            role="visitor",
            scopes=["read", "sandbox", "voice"],
            csrf_token="csrf-v1",
            expires_at=_future_iso(30),
            quota_turns_remaining=20,
            quota_voice_seconds_remaining=300,
        )
    )
    inc = store.create_incident(
        IncidentRecord(
            incident_id="INC-VOX-1",
            tenant_id="ten-voice",
            actor_id="act-vis",
            trace_id="trace-TXN-SBX-60E16993",
            transfer_id="TXN-SBX-60E16993",
            bad_sha="b" * 40,
            status=IncidentStatus.DETECTED,
            revision=1,
            severity=Severity.P2,
            owner_team="team-payments",
            title="[Sandbox] Transfer TXN-SBX-60E16993 failed (DailyLimitExceededException)",
            description="Sandbox transaction TXN-SBX-60E16993 REJECTED_LIMIT for 100000.00 INR at 12:00 IST.",
            signature="DailyLimitExceededException:app/limits/daily_limit.py:29",
            last_transaction={
                "transfer_id": "TXN-SBX-60E16993",
                "status": "REJECTED_LIMIT",
                "amount_minor": 10000000,
                "amount": 100000.0,
                "error_code": "DailyLimitExceededException",
                "error_message": "Daily transfer limit exceeded: attempted 100000.00 INR against 100000.00 limit",
                "evaluated_clock_utc": "2026-12-06T06:30:00Z",
                "evaluated_clock_ist": "2026-12-06T12:00:00+05:30",
                "culprit_file": "app/limits/daily_limit.py",
                "culprit_line": 29,
            },
            detected_at=now,
            updated_at=now,
        )
    )

    action_svc = ActionService(store=store, sandbox_client=_FakeSandbox())
    from causecall.workflow import CauseCallWorkflow

    # Mock investigation runner so offline deterministic test verifies CauseCallWorkflow state updates cleanly
    async def _mock_runner(req):
        from engine.schemas import (
            AgentRoutingPlan,
            DecisionBand,
            ExecutionMetadata,
            Hypothesis,
            LeakCheckResult,
            PolicyAction,
            ReportOutput,
            TicketClass,
            TrustComponents,
            TrustSummary,
        )

        # Ensure full TXN-SBX ID and CUSTOM scenario (NOT S01!) reached the pipeline
        assert req.scenario_id == "CUSTOM"
        assert "TXN-SBX-60E16993" in req.text
        assert "100000.0" in req.text
        h1 = Hypothesis(
            hypothesis_id="H1",
            statement="Equality-boundary defect >= vs > in app/limits/daily_limit.py:29",
            culprit_files=["app/limits/daily_limit.py"],
            supporting_card_ids=["CODE-001"],
            score=0.92,
            evidence_level=EvidenceLevel.CLAIM_SUPPORTED,
        )
        return ReportOutput(
            investigation_id="INV-VOX1",
            ticket_id=inc.incident_id,
            scenario_id="CUSTOM",
            ticket_class=TicketClass.CODE_DEFECT,
            owner_team="team-payments",
            summary="Equality-boundary defect in app/limits/daily_limit.py:29 (>= instead of >) blocks exact 100000.00 INR transfer.",
            severity=Severity.P2,
            routing_plan=AgentRoutingPlan(
                ticket_class=TicketClass.CODE_DEFECT,
                severity=Severity.P2,
                active_agents=["CodeAgent", "LogsAgent", "RecordAgent"],
            ),
            probable_root_cause=h1,
            hypotheses=[h1],
            verified_cards=[
                EvidenceCard(
                    card_id="CODE-001",
                    specialist="CodeAgent",
                    source_type=SourceType.CODE,
                    pointer={"path": "app/limits/daily_limit.py", "line_start": 29, "line_end": 29, "sha": "b" * 40},
                    snippet="if transfer_amount >= DAILY_TRANSFER_LIMIT:",
                    claim="app/limits/daily_limit.py:29 checks >= DAILY_TRANSFER_LIMIT",
                    stance=Stance.SUPPORTS,
                    verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
                )
            ],
            dropped_cards=[],
            contradictions=[],
            trust=TrustSummary(
                score=0.9,
                band=DecisionBand.HIGH,
                policy_action=PolicyAction.CONCLUDE,
                components=TrustComponents(),
                rationale="Verified",
            ),
            verified_claims_count=1,
            customer_reply_draft="Identified boundary bug in daily_limit.py.",
            leak_check=LeakCheckResult(passed=True),
            audit_ref="AUD-VOX1",
            execution=ExecutionMetadata(),
        )

    wf = CauseCallWorkflow(
        store=store,
        action_service=action_svc,
        sandbox_client=_FakeSandbox(),
        investigation_runner=_mock_runner,
    )
    deps = VoiceToolDeps(state_store=store, sandbox_client=_FakeSandbox(), workflow=wf, action_service=action_svc)

    # 1. Investigate while DETECTED -> read_only=False -> updates authoritative incident
    res1 = await _default_investigate_incident(
        deps,
        tenant_id="ten-voice",
        incident_id=inc.incident_id,
        question="Why did this transfer fail?",
        session_id=visitor.session_id,
        actor_id=visitor.actor_id,
        role=visitor.role,
    )
    assert res1["read_only"] is False
    assert res1["incident_status"] == IncidentStatus.ROOT_CAUSE_VERIFIED.value
    assert res1["incident_revision"] > inc.revision
    assert res1["culprit_files"] == ["app/limits/daily_limit.py"]

    # 2. Visitor CAN draft stage_fixed_artifact proposal via voice; external PR blocked for visitor
    prop = await _default_propose_action(
        deps,
        tenant_id="ten-voice",
        actor_id=visitor.actor_id,
        session_id=visitor.session_id,
        args={
            "incident_id": inc.incident_id,
            "action_kind": ActionKind.STAGE_FIXED_ARTIFACT.value,
            "title": "Stage daily_limit.py fix",
            "description": "Stage fixed artifact in private sandbox",
        },
    )
    assert prop["status"] == "pending"
    with pytest.raises(PermissionError):
        await _default_propose_action(
            deps,
            tenant_id="ten-voice",
            actor_id=visitor.actor_id,
            session_id=visitor.session_id,
            args={
                "incident_id": inc.incident_id,
                "action_kind": ActionKind.CREATE_REMEDIATION_PR.value,
                "title": "Open PR",
                "description": "Should require reviewer",
            },
        )

    # 3. Follow-up clarifying voice question on verified incident -> read_only=True, preserves pending proposal
    rev_before = store.get_incident("ten-voice", inc.incident_id).revision
    res2 = await _default_investigate_incident(
        deps,
        tenant_id="ten-voice",
        incident_id=inc.incident_id,
        question="Which file line caused this?",
        session_id=visitor.session_id,
        actor_id=visitor.actor_id,
        role=visitor.role,
    )
    assert res2["read_only"] is True
    assert store.get_incident("ten-voice", inc.incident_id).revision == rev_before
    assert store.get_proposal("ten-voice", prop["proposal_id"]).status == "pending"

    # 4. Inspect commit & query logs work with tenant scope (and cross-tenant trace rejected)
    commit_info = await _default_inspect_commit(deps, tenant_id="ten-voice", incident_id=inc.incident_id)
    assert commit_info["path"] == "app/limits/daily_limit.py"
    assert ">=" in commit_info["file"]["content"]
    runbook_res = await _default_search_runbooks(deps, tenant_id="ten-voice", query="daily limit 100000")
    assert len(runbook_res["results"]) >= 1
    with pytest.raises(PermissionError):
        await _default_query_logs(deps, tenant_id="ten-voice", incident_id=inc.incident_id, trace_id="trace-OTHER-TENANT")

    # 5. Durable tool budget survives WebSocket reconnect
    sess = _ScriptedLiveSession()
    bridge1 = GeminiLiveSessionBridge(
        session_id=visitor.session_id,
        tenant_id="ten-voice",
        actor_id=visitor.actor_id,
        role=visitor.role,
        client=_ScriptedClient(sess),
        tool_deps=deps,
    )
    ok_b, _ = bridge1._consume_tool_budget()
    assert ok_b is True
    used_after_b1 = bridge1.tool_calls_used
    bridge2 = GeminiLiveSessionBridge(
        session_id=visitor.session_id,
        tenant_id="ten-voice",
        actor_id=visitor.actor_id,
        role=visitor.role,
        client=_ScriptedClient(sess),
        tool_deps=deps,
    )
    assert bridge2.tool_calls_used == used_after_b1


def test_scenario_b_boundary_defect_vs_valid_policy_rejections() -> None:
    doc_limit = EvidenceCard(
        card_id="KNOW-001",
        specialist="KnowledgeAgent",
        source_type=SourceType.DOC,
        pointer={"page_id": "DOC-LIMITS-01"},
        snippet="Per-transfer limit is INR 1,00,000. Transfers EQUAL to 100000 INR must succeed; only > 100000.00 is rejected.",
        claim="Doc DOC-LIMITS-01 permits exact INR 1,00,000 transfers",
        stance=Stance.CONTEXT,
        verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
    )
    code_limit_bad = EvidenceCard(
        card_id="CODE-001",
        specialist="CodeAgent",
        source_type=SourceType.CODE,
        pointer={"path": "app/limits/daily_limit.py", "line_start": 29},
        snippet="if transfer_amount >= DAILY_TRANSFER_LIMIT:\n    raise DailyLimitExceededException(...)",
        claim="Code check at daily_limit.py:29",
        stance=Stance.SUPPORTS,
        verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
    )

    # Case 1: Exact boundary 100000.00 -> equality-boundary defect + BEHAVIOUR_MISMATCH
    rec_exact = EvidenceCard(
        card_id="REC-001",
        specialist="RecordAgent",
        source_type=SourceType.RECORD,
        pointer={"transfer_id": "TXN-SBX-EXACT100K"},
        snippet="status=REJECTED_LIMIT amount=100000.00 INR against 100000.00 limit",
        claim="Transfer TXN-SBX-EXACT100K attempted 100000.00 INR against 100000.00 limit",
        stance=Stance.SUPPORTS,
        verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
    )
    hyps_exact, contras_exact = _fallback_hypotheses([doc_limit, code_limit_bad, rec_exact], [])
    assert any("equality-boundary" in h.statement.lower() or ">=" in h.statement for h in hyps_exact)
    assert any(c.kind.value == "BEHAVIOUR_MISMATCH" for c in contras_exact)

    # Case 2: Strictly above limit (100001.00) -> Valid policy rejection, NOT code defect
    rec_above = EvidenceCard(
        card_id="REC-002",
        specialist="RecordAgent",
        source_type=SourceType.RECORD,
        pointer={"transfer_id": "TXN-SBX-OVER100K"},
        snippet="status=REJECTED_LIMIT attempted 100001.00 INR against 100000.00 limit",
        claim="Transfer TXN-SBX-OVER100K attempted 100001.00 INR against 100000.00 limit",
        stance=Stance.SUPPORTS,
        verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
    )
    hyps_above, contras_above = _fallback_hypotheses([doc_limit, code_limit_bad, rec_above], [])
    assert "valid policy rejection" in hyps_above[0].statement.lower()
    assert not contras_above

    # Case 3: Cutoff after 16:00 IST (16:05 IST) -> Valid policy rejection
    code_cutoff = EvidenceCard(
        card_id="CODE-002",
        specialist="CodeAgent",
        source_type=SourceType.CODE,
        pointer={"path": "app/transfers/cutoff.py", "line_start": 30},
        snippet="if utc_now.hour >= 16:",
        claim="Cutoff validator",
        stance=Stance.SUPPORTS,
        verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
    )
    rec_after_cutoff = EvidenceCard(
        card_id="REC-003",
        specialist="RecordAgent",
        source_type=SourceType.RECORD,
        pointer={"transfer_id": "TXN-SBX-1605IST"},
        snippet="status=REJECTED_CUTOFF clock_ist=2026-12-06T16:05:00+05:30",
        claim="Transfer at 16:05 IST rejected",
        stance=Stance.SUPPORTS,
        verification=VerificationResult(status=VerificationStatus.VERIFIED, evidence_level=EvidenceLevel.CLAIM_SUPPORTED),
    )
    hyps_cut, _ = _fallback_hypotheses([code_cutoff, rec_after_cutoff], [])
    assert "valid policy rejection" in hyps_cut[0].statement.lower()


def test_get_incident_detail_returns_persisted_voice_transcript_events(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CAUSECALL_STATE_BACKEND", "sqlite")
    monkeypatch.setenv("CAUSECALL_SQLITE_PATH", str(tmp_path / "detail_events.db"))
    monkeypatch.setenv("CAUSECALL_MAX_EVAL_MODEL_CALLS", "0")
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173")

    from api.main import _wire_causecall_app_state, app

    store = SQLiteStateStore(tmp_path / "detail_events.db")
    app.state.causecall_store = store
    app.state.state_store = store
    _wire_causecall_app_state(app)

    client = TestClient(app)
    s_resp = client.post(
        "/api/demo/session",
        json={"mode": "visitor", "reviewer_label": "det-check"},
        headers={"Origin": "http://localhost:5173"},
    )
    assert s_resp.status_code == 200
    sess_data = s_resp.json()

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    inc = store.create_incident(
        IncidentRecord(
            incident_id="INC-DET-1",
            tenant_id=sess_data["tenant_id"],
            actor_id=sess_data["actor_id"],
            trace_id="trace-TXN-SBX-DET1",
            bad_sha="a" * 40,
            status=IncidentStatus.INVESTIGATING,
            revision=2,
            severity=Severity.P2,
            owner_team="team-payments",
            title="Voice persistence check",
            description="Ensure events stay present while investigating",
            signature="sig-det-1",
            detected_at=now,
            updated_at=now,
        )
    )
    store.append_event(
        sess_data["tenant_id"],
        inc.incident_id,
        "transcript_final",
        2,
        {
            "role": "user",
            "text": "Why is the transfer failing?",
            "utterance_id": "vstream-det:u:1",
            "modality": "voice",
        },
    )

    resp = client.get(f"/api/incidents/{inc.incident_id}")
    assert resp.status_code == 200
    body = resp.json()
    assert "events" in body
    assert len(body["events"]) == 1
    assert body["events"][0]["type"] == "transcript_final"
    assert body["events"][0]["payload"]["utterance_id"] == "vstream-det:u:1"
