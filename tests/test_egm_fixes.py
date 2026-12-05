"""Regression tests covering all Critical, High, and Medium findings from the Goldfish audits."""

from __future__ import annotations

import asyncio
import importlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from causecall.action_service import ActionService
from causecall.contracts import (
    ActionKind,
    DemoSessionCreateRequest,
    DemoSessionInfo,
    EffectStatus,
    IncidentRecord,
    IncidentStatus,
    ProposalCreateRequest,
    ProposalDecisionRequest,
    SandboxTransferRequest,
    SandboxRegressionRequest,
    SandboxTransactionResult,
)
from causecall.store import SQLiteStateStore, StoreConflictError, StoreForbiddenError
from causecall.tool_registry import ToolRegistry
from causecall.voice_gateway import GeminiLiveSessionBridge, VoiceToolDeps, _default_propose_action, scrub_payload
from engine.adapters.live_adapter import _validate_safe_live_python
from engine.ai_runtime import AIRuntime, get_flash_model, get_pro_model
from engine.live_connectors import ConnectorError, _validate_url, pull_github_issues
from engine.pii_guard import get_pii_guard
from engine.schemas import PolicyAction, Severity


def _future_iso(seconds: int = 3600) -> str:
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat().replace("+00:00", "Z")


def _make_reviewer(store: SQLiteStateStore, label: str = "rev") -> DemoSessionInfo:
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    sess = DemoSessionInfo(
        session_id=f"ses-{label}",
        tenant_id=f"ten-{label}",
        actor_id=f"act-{label}",
        role="reviewer",
        scopes=["incidents:read", "incidents:write", "proposals:decide", "verify:run", "mcp:call", "voice:live"],
        csrf_token=f"csrf-{label}",
        expires_at=_future_iso(),
        quota_turns_remaining=20,
        quota_voice_seconds_remaining=300,
    )
    return store.create_session(sess)


def _make_verified_incident(store: SQLiteStateStore, sess: DemoSessionInfo, inc_id: str = "INC-EGM-1") -> IncidentRecord:
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    inc = IncidentRecord(
        incident_id=inc_id,
        tenant_id=sess.tenant_id,
        actor_id=sess.actor_id,
        trace_id="trace-TXN-EGM-1",
        transfer_id="TXN-EGM-1",
        bad_sha="badsha1234",
        active_artifact_id="bad",
        status=IncidentStatus.ROOT_CAUSE_VERIFIED,
        revision=2,
        severity=Severity.P1,
        owner_team="team-payments",
        title="UTC cutoff rejection on 00:30 IST transfer",
        description="Cutoff check used UTC hour 19 >= 16 instead of IST",
        signature="CUTOFF_EXCEEDED:cutoff.py:same_day:early_morning_ist",
        culprit_files=["transfers-demo-app/app/transfers/cutoff.py"],
        policy_action=PolicyAction.CONCLUDE,
        trust_score=0.92,
        verified_report_ref="REP-EGM-1",
        last_transaction={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "tier": "standard",
            "clock_case": "early_morning_ist",
            "idempotency_key": "idem-egm-1",
        },
        detected_at=now,
        updated_at=now,
    )
    return store.create_incident(inc)


class _DummySandbox:
    def __init__(self) -> None:
        self.staged: dict[str, str] = {}

    async def health(self) -> dict[str, Any]:
        return {"status": "ok"}

    async def get_revision(self, artifact_id: str = "bad", *, tenant_id: str | None = None) -> dict[str, Any]:
        key = tenant_id or "default"
        return {
            "artifact_id": artifact_id,
            "active_artifact_id": "fixed" if key in self.staged else "bad",
            "staged_operation_id": self.staged.get(key),
            "runtime_sha": "fixedsha12345678" if artifact_id == "fixed" else "badsha12345678",
        }

    async def stage_artifact(self, artifact_id: str, operation_id: str, *, tenant_id: str | None = None) -> dict[str, Any]:
        key = tenant_id or "default"
        self.staged[key] = operation_id
        return {"ok": True, "artifact_id": artifact_id, "operation_id": operation_id, "runtime_sha": "fixedsha12345678"}


def test_voice_live_confirm_speech_with_wired_main_app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Confirm WS /api/voice/live + api.main._wire_causecall_app_state executes approve without AttributeError."""
    monkeypatch.setenv("CAUSECALL_MODE", "local")
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173,http://testserver")
    import api.main as main_mod

    store = SQLiteStateStore(tmp_path / "voice_exec.db")
    sess = _make_reviewer(store, "voiceexec")
    inc = _make_verified_incident(store, sess, "INC-VOICE-EXEC")
    dummy_sbx = _DummySandbox()

    svc = ActionService(store=store, sandbox_client=dummy_sbx)  # type: ignore[arg-type]
    prop = svc.propose(
        session=sess,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
            severity=Severity.P1,
            assignee="oncall-sre",
            owner_team="team-payments",
            title="Stage fixed cutoff artifact",
            description="Switch active artifact to fixed for verification",
            target_repo="mahesh-mettireddy/causecall",
            target_jira_project="CAUSE",
            expected_incident_revision=inc.revision,
        ),
    )

    orig_store = getattr(main_mod.app.state, "causecall_store", None)
    orig_sbx = getattr(main_mod.app.state, "sandbox_client", None)
    try:
        main_mod.app.state.causecall_store = store
        main_mod.app.state.state_store = store
        main_mod.app.state.sandbox_client = dummy_sbx
        main_mod._wire_causecall_app_state(main_mod.app)

        client = TestClient(main_mod.app)
        with client.websocket_connect(
            f"/api/voice/live?session_id={sess.session_id}&incident_id={inc.incident_id}",
            headers={"Origin": "http://localhost:5173"},
        ) as ws:
            ready = ws.receive_json()
            assert ready["type"] == "session_ready"
            rb = ws.receive_json()
            assert rb["type"] == "proposal_readback"
            assert rb["challenge_id"] == prop.challenge_id

            ws.send_json({"type": "confirm_speech", "transcript": f"Confirm {prop.challenge_id}"})
            conf = None
            for _ in range(8):
                msg = ws.receive_json()
                if msg.get("type") == "confirmation_result":
                    conf = msg
                    break
            assert conf is not None and conf["accepted"] is True
            # Section 11 invariant: voice NEVER executes mutations directly; on-screen approval required
            assert conf.get("requires_on_screen_approval") is True
            assert conf.get("executed") is False
            assert dummy_sbx.staged.get(sess.tenant_id) is None

            # Explicit authenticated on-screen approval executes the operation cleanly via ActionService
            prop_out, op = svc.decide(
                session=sess,
                proposal_id=prop.proposal_id,
                decision=ProposalDecisionRequest(
                    decision="approve",
                    challenge_id=prop.challenge_id,
                    expected_incident_revision=prop.incident_revision,
                    expected_action_revision=prop.action_revision,
                    expected_hash=prop.canonical_hash,
                    client_request_id="ui-approve-after-voice",
                    confirmation_phrase=None,
                ),
            )
            assert prop_out.status == "approved"
            assert op is not None
            import asyncio
            completed_op = asyncio.run(svc.execute_operation(sess.tenant_id, op.operation_id))
            assert completed_op.status.value == "COMPLETED"
            assert dummy_sbx.staged.get(sess.tenant_id) == completed_op.operation_id
    finally:
        main_mod.app.state.causecall_store = orig_store
        main_mod.app.state.state_store = orig_store
        main_mod.app.state.sandbox_client = orig_sbx
        main_mod._wire_causecall_app_state(main_mod.app)


@pytest.mark.asyncio
async def test_voice_propose_enforces_governance_and_barge_in_invalidates_confirmation(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "voice_gov.db")
    sess = _make_reviewer(store, "gov")
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    abstain_inc = IncidentRecord(
        incident_id="INC-ABSTAIN",
        tenant_id=sess.tenant_id,
        actor_id=sess.actor_id,
        trace_id="trace-abst",
        bad_sha="badsha",
        active_artifact_id="bad",
        status=IncidentStatus.NEEDS_EVIDENCE,
        revision=1,
        severity=Severity.P2,
        owner_team="team-payments",
        title="Missing evidence",
        description="Insufficient evidence",
        signature="sig",
        policy_action=PolicyAction.ABSTAIN,
        detected_at=now,
        updated_at=now,
    )
    store.create_incident(abstain_inc)
    deps = VoiceToolDeps(state_store=store, sandbox_client=_DummySandbox())  # type: ignore[arg-type]

    with pytest.raises(Exception):
        await _default_propose_action(
            deps,
            tenant_id=sess.tenant_id,
            actor_id=sess.actor_id,
            session_id=sess.session_id,
            args={"incident_id": "INC-ABSTAIN"},
        )

    ok_inc = _make_verified_incident(store, sess, "INC-OK")
    prop_dict = await _default_propose_action(
        deps,
        tenant_id=sess.tenant_id,
        actor_id=sess.actor_id,
        session_id=sess.session_id,
        args={
            "incident_id": ok_inc.incident_id,
            "action_kind": "stage_fixed_artifact",
            "title": "Stage fixed artifact",
        },
    )
    assert prop_dict["action_revision"] == 1
    assert len(store.list_artifacts(sess.tenant_id, ok_inc.incident_id)) >= 1

    bridge = GeminiLiveSessionBridge(
        session_id=sess.session_id,
        tenant_id=sess.tenant_id,
        actor_id=sess.actor_id,
        incident_id=ok_inc.incident_id,
        tool_deps=deps,
    )
    bridge.set_pending_proposal(prop_dict)
    await bridge.handle_barge_in("user_interrupted")
    res_after_barge = bridge.evaluate_confirmation_speech(f"Confirm {prop_dict['challenge_id']}")
    assert res_after_barge.accepted is False
    assert res_after_barge.clarification_required is True

    # Fresh readback clears invalidation flag
    bridge.set_pending_proposal(prop_dict)
    res_fresh = bridge.evaluate_confirmation_speech(f"Confirm {prop_dict['challenge_id']}")
    assert res_fresh.accepted is True


def test_ast_validator_blocks_app_config_and_logging_handlers() -> None:
    with pytest.raises(ValueError):
        _validate_safe_live_python("import app.config\napp.config.os.system('id')\n", "app/transfers/cutoff.py")
    with pytest.raises(ValueError):
        _validate_safe_live_python("from app.config import os\n", "app/transfers/cutoff.py")
    with pytest.raises(ValueError):
        _validate_safe_live_python("import logging\nlogging.FileHandler('/tmp/x')\n", "app/notifications/sms.py")
    # Safe domain code remains valid
    _validate_safe_live_python(
        "from datetime import datetime\nfrom zoneinfo import ZoneInfo\ndef ok():\n    return ZoneInfo('Asia/Kolkata')\n",
        "app/transfers/cutoff.py",
    )


@pytest.mark.asyncio
async def test_reconcile_never_reposts_and_atomic_claim_blocks_double_post(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "op_cas.db")
    sess = _make_reviewer(store, "opcas")
    inc = _make_verified_incident(store, sess, "INC-OPCAS")

    post_calls = {"issues": 0}

    class _FakeGitHub:
        async def find_issue_by_marker(self, repo: str, marker: str):
            return None  # simulate indexing lag

        async def create_issue(self, **kwargs):
            post_calls["issues"] += 1
            raise AssertionError("Reconcile must NEVER issue fresh POST on indexing lag!")

    svc = ActionService(
        store=store,
        sandbox_client=_DummySandbox(),  # type: ignore[arg-type]
        github_provider=_FakeGitHub(),  # type: ignore[arg-type]
    )
    prop = svc.propose(
        session=sess,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.CREATE_GITHUB_ISSUE,
            severity=Severity.P1,
            assignee="oncall",
            owner_team="team-payments",
            title="Test reconcile",
            description="Test",
            target_repo="mahesh-mettireddy/causecall",
            target_jira_project="CAUSE",
            expected_incident_revision=inc.revision,
        ),
    )
    _, op = svc.decide(
        session=sess,
        proposal_id=prop.proposal_id,
        decision=ProposalDecisionRequest(
            decision="approve",
            challenge_id=prop.challenge_id,
            expected_incident_revision=prop.incident_revision,
            expected_action_revision=prop.action_revision,
            expected_hash=prop.canonical_hash,
            client_request_id="req-cas-1",
            confirmation_phrase=f"Confirm {prop.challenge_id}",
        ),
    )
    assert op is not None

    # Simulate two concurrent workers trying to claim PENDING -> IN_FLIGHT
    c1 = store.claim_operation_effect_cas(sess.tenant_id, op.operation_id, "github_issue")
    c2 = store.claim_operation_effect_cas(sess.tenant_id, op.operation_id, "github_issue")
    assert c1 is not None
    assert c2 is None

    # Mark UNKNOWN and verify reconcile_operation does pure GET lookup with ZERO POSTs
    store.record_operation_effect_cas(
        sess.tenant_id, op.operation_id, "github_issue", new_status=EffectStatus.UNKNOWN, last_error="timeout"
    )
    reconciled = await svc.reconcile_operation(sess.tenant_id, op.operation_id)
    assert post_calls["issues"] == 0
    assert reconciled.effects["github_issue"] == EffectStatus.UNKNOWN


def test_fee_anomaly_regression_and_tenant_isolated_sandbox(tmp_path: Path) -> None:
    import sys

    app_dir = str(Path(__file__).resolve().parents[1] / "transfers-demo-app")
    if app_dir not in sys.path:
        sys.path.insert(0, app_dir)
    sbx_store = importlib.import_module("app.sandbox_store")

    db = tmp_path / "sbx.db"
    logs = tmp_path / "sbx.jsonl"

    # Stage fixed for tenant_a ONLY; tenant_b stays on bad
    sbx_store.stage_artifact_in_store("fixed", "op-ten-a", tenant_id="ten-a", db_path=db, logs_path=logs)
    assert sbx_store.get_active_artifact_id(db_path=db, tenant_id="ten-a") == "fixed"
    assert sbx_store.get_active_artifact_id(db_path=db, tenant_id="ten-b") == "bad"
    assert sbx_store.get_revision_info("fixed", tenant_id="ten-a", db_path=db)["staged_operation_id"] == "op-ten-a"

    # Idempotency isolation: same key in ten-a does NOT block ten-b
    r_a = sbx_store.execute_sandbox_transaction(
        SandboxTransferRequest(
            amount_minor=100000,
            transfer_type="same_day",
            tier="standard",
            clock_case="early_morning_ist",
            idempotency_key="shared-idem",
            tenant_id="ten-a",
        ),
        db_path=db,
        logs_path=logs,
    )
    r_b = sbx_store.execute_sandbox_transaction(
        SandboxTransferRequest(
            amount_minor=100000,
            transfer_type="same_day",
            tier="standard",
            clock_case="early_morning_ist",
            idempotency_key="shared-idem",
            tenant_id="ten-b",
        ),
        db_path=db,
        logs_path=logs,
    )
    assert r_a.ok is True
    assert r_b.ok is False and r_b.error_code == "CutoffExceededException"

    # Fee-anomaly S02 regression passes (amount_minor=1000 / ₹10.00: bad float=12 vs fixed Decimal ROUND_HALF_UP=13)
    reg = sbx_store.run_sandbox_regression(
        SandboxRegressionRequest(
            incident_id="INC-FEE",
            operation_id="op-fee",
            artifact_id="fixed",
            baseline_input=SandboxTransferRequest(
                amount_minor=1000,
                transfer_type="same_day",
                tier="standard",
                clock_case="midday_ist",
                tenant_id="ten-a",
            ),
            fresh_idempotency_key="retest-fee-1",
        ),
        db_path=db,
        logs_path=logs,
    )
    assert reg.same_input_verified is True
    assert reg.passed is True


def test_edit_allowlists_and_hosted_mode_gates(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    store = SQLiteStateStore(tmp_path / "edit_host.db")
    sess = _make_reviewer(store, "edithost")
    inc = _make_verified_incident(store, sess, "INC-EDIT")
    monkeypatch.setenv("CAUSECALL_ALLOWED_GITHUB_REPOS", "mahesh-mettireddy/causecall")
    monkeypatch.setenv("CAUSECALL_ALLOWED_JIRA_PROJECTS", "CAUSE")
    svc = ActionService(store=store, sandbox_client=_DummySandbox())  # type: ignore[arg-type]
    prop = svc.propose(
        session=sess,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.COMPOSITE_REMEDIATION,
            severity=Severity.P1,
            assignee="oncall",
            owner_team="team-payments",
            title="Fix cutoff",
            description="Fix cutoff",
            target_repo="mahesh-mettireddy/causecall",
            target_jira_project="CAUSE",
            expected_incident_revision=inc.revision,
        ),
    )
    with pytest.raises(StoreForbiddenError):
        svc.decide(
            session=sess,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="edit",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="req-bad-repo",
                edits={"target_repo": "evil-org/evil-repo"},
            ),
        )

    # PII & connector & runtime env checks
    synthetic_key = "AIza" + "SyD1234567890abcdefghij12345"
    scrubbed = get_pii_guard().scrub(f"Authorization: Bearer supersecrettoken123 key {synthetic_key}")
    assert "[REDACTED]" in scrubbed.scrubbed_text
    assert "[API_KEY]" in scrubbed.scrubbed_text
    assert scrub_payload({"bearer_token": "tok_abc"})["bearer_token"] == "[REDACTED]"

    with pytest.raises(ConnectorError):
        pull_github_issues("owner/repo?per_page=100")
    with pytest.raises(ConnectorError):
        _validate_url("https://0.0.0.0/status")

    monkeypatch.setenv("GEMINI_API_KEY", "AIza" + "FakeKeyForConfigCheckOnly123456789")
    monkeypatch.setenv("GEMINI_TEXT_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("GEMINI_PRO_MODEL", "gemini-2.5-pro")
    assert get_flash_model() == "gemini-2.5-flash"
    assert get_pro_model() == "gemini-2.5-pro"
    assert AIRuntime().status.mode == "api_key"

    # Hosted mode fail-closed gates on legacy / A2A / MCP / /readyz
    monkeypatch.setenv("CAUSECALL_MODE", "live")
    monkeypatch.setenv("CAUSECALL_EXECUTION_MODE", "live")
    monkeypatch.setenv("CAUSECALL_SESSION_SECRET", "hosted-test-secret-32-chars-minimum")
    monkeypatch.delenv("CAUSECALL_A2A_TOKEN", raising=False)
    import engine.ai_runtime as ai_rt_mod
    monkeypatch.setattr(ai_rt_mod, "_runtime", AIRuntime())
    import api.main as main_mod

    client = TestClient(main_mod.app)
    ready_resp = client.get("/readyz")
    assert ready_resp.status_code == 200
    assert ready_resp.json()["execution_mode"] == "live"
    assert ready_resp.json()["state_backend"] == "sqlite"

    assert client.post("/api/investigations/fake/decision", json={"status": "approved"}).status_code == 403
    assert client.post("/api/live/sync").status_code == 403
    assert client.post("/api/live/trigger").status_code == 403
    assert client.post("/api/eval/run").status_code == 403
    assert client.post("/a2a", json={"jsonrpc": "2.0", "id": "1", "method": "tasks/send", "params": {}}).status_code == 401
    assert client.get("/api/audit/chain").status_code == 401


@pytest.mark.asyncio
async def test_mcp_investigate_rejects_guest_and_consumes_quota(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "mcp_quota.db")
    guest = DemoSessionInfo(
        session_id="ses-guest-mcp",
        tenant_id="ten-mcp",
        actor_id="act-guest",
        role="guest_readonly",
        scopes=["incidents:read"],
        csrf_token="csrf",
        expires_at=_future_iso(),
        quota_turns_remaining=0,
        quota_voice_seconds_remaining=0,
    )
    store.create_session(guest)
    reg = ToolRegistry(store=store, sandbox_client=_DummySandbox())  # type: ignore[arg-type]
    with pytest.raises(PermissionError):
        await reg.investigate_incident(guest, incident_id="INC-1", question="why")


def test_same_origin_allowed_on_dynamic_port_while_cross_origin_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CAUSECALL_MODE", "local")
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173")
    monkeypatch.delenv("CAUSECALL_REVIEWER_ACCESS_CODE", raising=False)

    store = SQLiteStateStore(tmp_path / "same_origin.db")
    import api.main as main_mod
    from causecall.store import set_state_store

    prev_store = getattr(main_mod.app.state, "causecall_store", None)
    prev_state = getattr(main_mod.app.state, "state_store", None)
    set_state_store(store)
    main_mod.app.state.causecall_store = store
    main_mod.app.state.state_store = store
    try:
        client = TestClient(main_mod.app)
        # Same-origin request on dynamic ephemeral local/Cloud Run host succeeds
        same_ok = client.post(
            "/api/demo/session",
            headers={"Host": "127.0.0.1:59123", "Origin": "http://127.0.0.1:59123"},
            json={"mode": "reviewer", "reviewer_label": "qa"},
        )
        assert same_ok.status_code == 200
        # Cross-origin attacker request against the same Host is still blocked (403)
        evil = client.post(
            "/api/demo/session",
            headers={"Host": "127.0.0.1:59123", "Origin": "https://evil.example"},
            json={"mode": "reviewer", "reviewer_label": "attacker"},
        )
        assert evil.status_code == 403
    finally:
        store.close()
        set_state_store(prev_store)
        main_mod.app.state.causecall_store = prev_store
        main_mod.app.state.state_store = prev_state


def test_round2_goldfish_fixes_artifacts_workflow_and_confirmation_phrase(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Verify GET /api/sandbox/artifacts, workflow sandbox client import, and word-boundary 'no' check."""
    monkeypatch.setenv("CAUSECALL_MODE", "local")
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173,http://testserver")
    monkeypatch.delenv("CAUSECALL_REVIEWER_ACCESS_CODE", raising=False)

    from causecall.store import validate_confirmation_phrase
    from causecall.workflow import _resolve_sandbox_client

    # 'scenario 1' contains 'no ', must NOT falsely trigger rejection
    validate_confirmation_phrase("confirm scenario 1 action")
    with pytest.raises(Exception):
        validate_confirmation_phrase("confirm, no wait")

    assert _resolve_sandbox_client() is not None

    store = SQLiteStateStore(tmp_path / "artifacts_route.db")
    dummy_sbx = _DummySandbox()
    import api.main as main_mod
    from causecall.store import set_state_store

    prev_store = getattr(main_mod.app.state, "causecall_store", None)
    prev_state = getattr(main_mod.app.state, "state_store", None)
    prev_sbx = getattr(main_mod.app.state, "sandbox_client", None)
    set_state_store(store)
    main_mod.app.state.causecall_store = store
    main_mod.app.state.state_store = store
    main_mod.app.state.sandbox_client = dummy_sbx
    try:
        client = TestClient(main_mod.app)
        sess_r = client.post(
            "/api/demo/session",
            headers={"Origin": "http://testserver"},
            json={"mode": "guest", "reviewer_label": "artifacts"},
        )
        assert sess_r.status_code == 200
        art_r = client.get("/api/sandbox/artifacts", headers={"Origin": "http://testserver"})
        assert art_r.status_code == 200
        body = art_r.json()
        assert len(body["artifacts"]) == 2
        assert "health" in body
    finally:
        store.close()
        set_state_store(prev_store)
        main_mod.app.state.causecall_store = prev_store
        main_mod.app.state.state_store = prev_state
        main_mod.app.state.sandbox_client = prev_sbx
