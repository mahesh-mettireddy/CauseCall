"""Phase 2 security, governance, CAS, isolation, PII, and local latency release gates (Workstream D)."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import socket
import statistics
import sys
import threading
import time
from pathlib import Path
from typing import Any, AsyncIterator, Optional

import httpx
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
import uvicorn

from api.main import _wire_causecall_app_state, app
from causecall.action_service import ActionGateError, ActionService
from causecall.auth import CSRF_HEADER_NAME, SESSION_COOKIE_NAME, SESSION_TOKEN_HEADER, create_demo_session
from causecall.contracts import (
    ActionKind,
    DemoSessionCreateRequest,
    DemoSessionInfo,
    EffectStatus,
    IncidentRecord,
    IncidentStatus,
    OperationStatus,
    ProposalCreateRequest,
    ProposalDecisionRequest,
    SandboxRegressionRequest,
    SandboxRegressionResult,
    SandboxTransactionResult,
    SandboxTransferRequest,
    VerifyCloseRequest,
)
from causecall.integrations.providers import GitHubProvider, JiraProvider
from causecall.ports import SandboxClient
from causecall.store import SQLiteStateStore, StoreConflictError, StoreValidationError, set_state_store
from engine.schemas import PolicyAction, Severity


_DEMO_APP_DIR = Path(__file__).resolve().parents[1] / "transfers-demo-app"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class _IsolatedFakeSandbox(SandboxClient):
    """Deterministic in-memory SandboxClient for security & governance tests."""

    def __init__(self) -> None:
        self.active_artifact = "bad"
        self.staged_ops: list[tuple[str, str]] = []
        self.bad_sha = "1111111111111111111111111111111111111111"
        self.fixed_sha = "2222222222222222222222222222222222222222"

    async def health(self) -> dict[str, Any]:
        return {"status": "ok", "active_artifact_id": self.active_artifact}

    async def execute_transaction(self, req: SandboxTransferRequest) -> SandboxTransactionResult:
        if req.artifact_id and req.artifact_id != self.active_artifact:
            raise RuntimeError(
                f"Requested artifact '{req.artifact_id}' is not staged; active artifact is '{self.active_artifact}'"
            )
        art = self.active_artifact
        fail = art == "bad" and req.clock_case == "early_morning_ist"
        sha = self.bad_sha if art == "bad" else self.fixed_sha
        return SandboxTransactionResult(
            ok=not fail,
            status="FAILED" if fail else "COMPLETED",
            http_status=400 if fail else 200,
            transfer_id="TXN-SEC-101" if fail else "TXN-SEC-102",
            trace_id="trace-sec-001" if fail else "trace-sec-002",
            amount_minor=req.amount_minor,
            fee_minor=0 if fail else (req.amount_minor * 125) // 10000,
            transfer_type=req.transfer_type,
            tier=req.tier,
            artifact_id=art,
            runtime_sha=sha,
            evaluated_clock_utc="2026-10-13T19:00:00Z",
            evaluated_clock_ist="2026-10-14T00:30:00+05:30",
            error_code="CUTOFF_EXCEEDED" if fail else None,
            error_message="Cutoff 16:00 exceeded for caller [ACCT_REDACTED]" if fail else None,
            culprit_file="app/transfers/cutoff.py" if fail else None,
            culprit_line=24 if fail else None,
            log_ids=["LOG-SBX-SEC1"] if fail else [],
        )

    async def query_logs(self, *, trace_id: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        return [
            {
                "log_id": "LOG-SBX-SEC1",
                "ts": "2026-10-13T19:00:00Z",
                "service": "transfers",
                "level": "ERROR",
                "trace_id": trace_id or "trace-sec-001",
                "message": "CutoffExceededException in app/transfers/cutoff.py",
            }
        ][:limit]

    async def get_transaction(self, transfer_id: str) -> Optional[dict[str, Any]]:
        return {"transfer_id": transfer_id, "status": "FAILED", "amount_minor": 4500000}

    async def get_revision(self, artifact_id: str = "bad") -> dict[str, Any]:
        target = artifact_id or self.active_artifact
        return {
            "artifact_id": target,
            "active_artifact_id": self.active_artifact,
            "runtime_sha": self.bad_sha if target == "bad" else self.fixed_sha,
            "staged_operation_id": self.staged_ops[-1][1] if (target == "fixed" and self.staged_ops) else None,
        }

    async def run_regression(self, req: SandboxRegressionRequest) -> SandboxRegressionResult:
        return SandboxRegressionResult(
            passed=True,
            artifact_id=req.artifact_id,
            runtime_sha=self.fixed_sha,
            pytest_passed=True,
            pytest_summary="5 passed in 0.12s",
            before_outcome={"ok": False, "error_code": "CUTOFF_EXCEEDED"},
            after_outcome={"ok": True, "status": "COMPLETED"},
            same_input_verified=True,
            trace_id="trace-reg-sec",
            ledger_record={"transfer_id": "TXN-REG-SEC", "status": "COMPLETED"},
            verified_at="2026-12-05T00:00:00Z",
        )

    async def stage_artifact(self, artifact_id: str, operation_id: str) -> dict[str, Any]:
        self.active_artifact = artifact_id
        self.staged_ops.append((artifact_id, operation_id))
        return {
            "ok": True,
            "artifact_id": artifact_id,
            "runtime_sha": self.fixed_sha if artifact_id == "fixed" else self.bad_sha,
            "operation_id": operation_id,
        }


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Isolate StateStore, SandboxClient, and env vars for deterministic security tests."""
    db_path = tmp_path / "causecall_sec.db"
    store = SQLiteStateStore(db_path=db_path)
    sandbox = _IsolatedFakeSandbox()

    monkeypatch.setenv("CAUSECALL_MODE", "local")
    monkeypatch.setenv("STATE_BACKEND", "sqlite")
    monkeypatch.setenv("CAUSECALL_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("CAUSECALL_SESSION_SECRET", "unit-test-hmac-secret-32-bytes-ok")
    monkeypatch.setenv(
        "CAUSECALL_CORS_ORIGINS",
        "http://localhost:8080,http://127.0.0.1:8080,http://testserver",
    )
    monkeypatch.delenv("CAUSECALL_REVIEWER_ACCESS_CODE", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("JIRA_API_TOKEN", raising=False)
    monkeypatch.delenv("JIRA_BASE_URL", raising=False)

    prev_store = getattr(app.state, "causecall_store", None)
    prev_state_store = getattr(app.state, "state_store", None)
    prev_sandbox = getattr(app.state, "sandbox_client", None)
    prev_vdeps = getattr(app.state, "voice_tool_deps", None)

    set_state_store(store)
    app.state.causecall_store = store
    app.state.state_store = store
    app.state.sandbox_client = sandbox
    _wire_causecall_app_state(app)

    try:
        yield store, sandbox
    finally:
        store.close()
        set_state_store(prev_store)
        app.state.causecall_store = prev_store
        app.state.state_store = prev_state_store
        app.state.sandbox_client = prev_sandbox
        app.state.voice_tool_deps = prev_vdeps


def _create_session(client: TestClient, *, mode: str = "reviewer", access_code: Optional[str] = None, label: str = "sec") -> dict[str, Any]:
    resp = client.post(
        "/api/demo/session",
        json={"mode": mode, "access_code": access_code, "reviewer_label": label},
    )
    assert resp.status_code == 200
    data = resp.json()
    token = resp.headers.get(SESSION_TOKEN_HEADER) or client.cookies.get(SESSION_COOKIE_NAME)
    assert token
    return {"info": data, "token": token, "csrf": data["csrf_token"]}


def _auth_headers(sess: dict[str, Any], *, include_csrf: bool = True, origin: str = "http://localhost:8080") -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {sess['token']}",
        "Origin": origin,
    }
    if include_csrf:
        headers[CSRF_HEADER_NAME] = sess["csrf"]
    return headers


def _seed_verified_incident(store: SQLiteStateStore, session_info: DemoSessionInfo) -> IncidentRecord:
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    inc = IncidentRecord(
        incident_id=f"INC-SEC-{session_info.tenant_id[-4:]}",
        tenant_id=session_info.tenant_id,
        actor_id=session_info.actor_id,
        trace_id="trace-sec-001",
        transfer_id="TXN-SEC-101",
        bad_sha="1111111111111111111111111111111111111111",
        status=IncidentStatus.ROOT_CAUSE_VERIFIED,
        revision=2,
        severity=Severity.P1,
        owner_team="team-payments",
        title="CUTOFF_EXCEEDED on same_day transfer",
        description="Cutoff compared UTC instead of IST.",
        signature="CUTOFF_EXCEEDED:app/transfers/cutoff.py:same_day:early_morning_ist",
        culprit_files=["app/transfers/cutoff.py"],
        policy_action=PolicyAction.CONCLUDE,
        trust_score=0.92,
        verified_report_ref="REP-SEC-001",
        last_transaction={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "tier": "standard",
            "clock_case": "early_morning_ist",
        },
        detected_at=now,
        updated_at=now,
    )
    return store.create_incident(inc)


# ---------------------------------------------------------------------------
# 1. Streamed / Chunked Request Body > 64 KB (HTTP 413) via Real Uvicorn HTTP
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_streamed_chunked_oversized_body_returns_413_via_uvicorn(isolated_env) -> None:
    """Real HTTP/1.1 Transfer-Encoding: chunked payload >64 KB without Content-Length returns 413."""
    port = _free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        deadline = time.monotonic() + 5.0
        while not server.started and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert server.started

        async def _chunked_payload() -> AsyncIterator[bytes]:
            yield b'{"reviewer_label":"'
            for _ in range(5):
                yield b"A" * 16384  # 81,920 bytes > 65,536 default limit
            yield b'","mode":"reviewer"}'

        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=10.0) as client:
            resp = await client.post(
                "/api/demo/session",
                headers={"Content-Type": "application/json"},
                content=_chunked_payload(),
            )
            assert resp.status_code == 413
            assert "65536" in resp.json().get("detail", "")
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


# ---------------------------------------------------------------------------
# 2. Cross-Tenant IDOR Prevention (REST, SSE, Audit, Handover, WS)
# ---------------------------------------------------------------------------

def test_cross_tenant_idor_blocked_across_rest_sse_and_ws(isolated_env) -> None:
    store, _ = isolated_env
    with TestClient(app) as client_a, TestClient(app) as client_b:
        sess_a = _create_session(client_a, label="tenantA")
        sess_b = _create_session(client_b, label="tenantB")
        assert sess_a["info"]["tenant_id"] != sess_b["info"]["tenant_id"]

        inc_a = _seed_verified_incident(store, DemoSessionInfo(**sess_a["info"]))

        # Create & approve a proposal in tenant A so proposal_id and operation_id exist
        hdr_a = _auth_headers(sess_a)
        prop_r = client_a.post(
            f"/api/incidents/{inc_a.incident_id}/proposals",
            headers=hdr_a,
            json={
                "action_kind": "stage_fixed_artifact",
                "severity": "P1",
                "assignee": "oncall",
                "title": "Stage fixed cutoff artifact",
                "description": "Verify cutoff fix in sandbox.",
                "target_repo": "mahesh-mettireddy/causecall",
                "target_jira_project": "CC",
                "expected_incident_revision": inc_a.revision,
            },
        )
        assert prop_r.status_code == 201
        prop_a = prop_r.json()

        dec_r = client_a.post(
            f"/api/proposals/{prop_a['proposal_id']}/decision",
            headers=hdr_a,
            json={
                "decision": "approve",
                "challenge_id": prop_a["challenge_id"],
                "expected_incident_revision": prop_a["incident_revision"],
                "expected_action_revision": prop_a["action_revision"],
                "expected_hash": prop_a["canonical_hash"],
                "client_request_id": "idor-approve-a",
                "confirmation_phrase": "approve remediation",
            },
        )
        assert dec_r.status_code == 200
        op_id = dec_r.json()["operation"]["operation_id"]

        hdr_b = _auth_headers(sess_b)
        assert client_b.get(f"/api/incidents/{inc_a.incident_id}", headers=hdr_b).status_code in (403, 404)
        assert client_b.post(
            f"/api/incidents/{inc_a.incident_id}/turns",
            headers=hdr_b,
            json={"message": "Inspect tenant A", "client_request_id": "idor-turn-b", "modality": "text"},
        ).status_code in (403, 404)
        assert client_b.post(
            f"/api/incidents/{inc_a.incident_id}/proposals",
            headers=hdr_b,
            json={
                "action_kind": "stage_fixed_artifact",
                "severity": "P1",
                "assignee": "attacker",
                "title": "Cross-tenant proposal",
                "description": "Should fail",
                "target_repo": "mahesh-mettireddy/causecall",
                "target_jira_project": "CC",
                "expected_incident_revision": inc_a.revision,
            },
        ).status_code in (403, 404)
        assert client_b.post(
            f"/api/proposals/{prop_a['proposal_id']}/decision",
            headers=hdr_b,
            json={
                "decision": "reject",
                "challenge_id": prop_a["challenge_id"],
                "expected_incident_revision": prop_a["incident_revision"],
                "expected_action_revision": prop_a["action_revision"],
                "expected_hash": prop_a["canonical_hash"],
                "client_request_id": "idor-dec-b",
            },
        ).status_code in (403, 404)
        assert client_b.get(f"/api/operations/{op_id}", headers=hdr_b).status_code in (403, 404)
        assert client_b.get(f"/api/incidents/{inc_a.incident_id}/events", headers=hdr_b).status_code in (403, 404)
        assert client_b.get(f"/api/incidents/{inc_a.incident_id}/audit", headers=hdr_b).status_code in (403, 404)
        assert client_b.get(f"/api/incidents/{inc_a.incident_id}/handover", headers=hdr_b).status_code in (403, 404)

        # Client-supplied tenant_id override in sandbox transaction -> 403
        override_r = client_b.post(
            "/api/sandbox/transactions",
            headers=hdr_b,
            json={
                "amount_minor": 4500000,
                "transfer_type": "same_day",
                "clock_case": "early_morning_ist",
                "tenant_id": sess_a["info"]["tenant_id"],
            },
        )
        assert override_r.status_code == 403

        # Cross-tenant WS /api/voice/live?incident_id=<tenantA> -> closed 1008
        with pytest.raises(WebSocketDisconnect) as ws_exc:
            with client_b.websocket_connect(
                f"/api/voice/live?incident_id={inc_a.incident_id}&token={sess_b['token']}",
                headers={"origin": "http://localhost:8080"},
            ) as ws:
                ws.receive_text()
        assert ws_exc.value.code == 1008


# ---------------------------------------------------------------------------
# 3. Auth, Guest Role, Access Code, CSRF, Origin, and Unsafe Dev Routes
# ---------------------------------------------------------------------------

def test_auth_role_csrf_origin_and_unsafe_dev_routes(isolated_env, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _ = isolated_env
    with TestClient(app) as client:
        # Unauthenticated write -> 401
        assert client.post(
            "/api/sandbox/transactions",
            json={"amount_minor": 4500000, "transfer_type": "same_day", "clock_case": "early_morning_ist"},
        ).status_code == 401
        assert client.post(
            "/api/incidents",
            json={"title": "Unauth incident", "description": "Must fail"},
        ).status_code == 401
        assert client.post(
            "/api/proposals/PROP-fake/decision",
            json={
                "decision": "reject",
                "challenge_id": "CHG-fake",
                "expected_incident_revision": 1,
                "expected_action_revision": 1,
                "expected_hash": "a" * 64,
                "client_request_id": "unauth-dec",
            },
        ).status_code == 401

        # Access code gating: wrong/missing code yields guest_readonly; correct yields reviewer
        monkeypatch.setenv("CAUSECALL_REVIEWER_ACCESS_CODE", "top-secret-demo-code")
        wrong_sess = _create_session(client, mode="reviewer", access_code="wrong-code", label="wrong")
        assert wrong_sess["info"]["role"] == "guest_readonly"
        assert client.get("/api/incidents", headers=_auth_headers(wrong_sess, include_csrf=False)).status_code == 200
        assert client.post(
            "/api/sandbox/transactions",
            headers=_auth_headers(wrong_sess),
            json={"amount_minor": 4500000, "transfer_type": "same_day", "clock_case": "early_morning_ist"},
        ).status_code == 403
        assert client.post(
            "/api/incidents",
            headers=_auth_headers(wrong_sess),
            json={"title": "Guest blocked", "description": "Cannot write"},
        ).status_code == 403

        valid_sess = _create_session(client, mode="reviewer", access_code="top-secret-demo-code", label="valid")
        assert valid_sess["info"]["role"] == "reviewer"

        # Cookie auth on mutating POST without CSRF or with wrong CSRF -> 403
        with TestClient(app) as cookie_client:
            cookie_sess = _create_session(cookie_client, mode="reviewer", access_code="top-secret-demo-code", label="csrf")
            no_csrf = cookie_client.post(
                "/api/incidents",
                json={"title": "Missing CSRF", "description": "Should fail"},
            )
            assert no_csrf.status_code == 403
            bad_csrf = cookie_client.post(
                "/api/incidents",
                headers={CSRF_HEADER_NAME: "invalid-csrf-token"},
                json={"title": "Bad CSRF", "description": "Should fail"},
            )
            assert bad_csrf.status_code == 403
            good_csrf = cookie_client.post(
                "/api/incidents",
                headers={CSRF_HEADER_NAME: cookie_sess["csrf"]},
                json={"title": "Valid CSRF", "description": "Should pass"},
            )
            assert good_csrf.status_code == 201

        # Disallowed Origin -> 403 on REST & 1008 on WS
        evil_origin = {"Origin": "https://evil.example"}
        assert client.post("/api/demo/session", headers=evil_origin, json={"mode": "guest"}).status_code == 403
        assert client.get(
            "/api/incidents",
            headers={**_auth_headers(valid_sess, include_csrf=False), **evil_origin},
        ).status_code == 403
        with pytest.raises(WebSocketDisconnect) as ws_origin_exc:
            with client.websocket_connect(
                f"/api/voice/live?token={valid_sess['token']}",
                headers={"origin": "https://evil.example"},
            ) as ws:
                ws.receive_text()
        assert ws_origin_exc.value.code == 1008

        # Unsafe dev routes blocked when disabled OR in non-local mode
        monkeypatch.setenv("CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES", "false")
        assert client.post("/api/live/commit", json={"path": "app/transfers/cutoff.py", "content": "x=1"}).status_code == 403
        assert client.post("/api/live/reset", json={}).status_code == 403

        monkeypatch.delenv("CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES", raising=False)
        monkeypatch.setenv("CAUSECALL_MODE", "live")
        assert client.post("/api/live/commit", json={"path": "app/transfers/cutoff.py", "content": "x=1"}).status_code == 403
        assert client.post("/api/live/reset", json={}).status_code == 403


# ---------------------------------------------------------------------------
# 4. Governance, CAS Concurrency, Expiry, Ambiguous Voice, & Sandbox Isolation
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_concurrent_approve_cas_allows_strictly_one_execution(isolated_env) -> None:
    store, sandbox = isolated_env
    session, _ = create_demo_session(DemoSessionCreateRequest(mode="reviewer", reviewer_label="cas"), store)
    inc = _seed_verified_incident(store, session)
    svc = ActionService(
        store=store,
        sandbox_client=sandbox,
        github_provider=GitHubProvider(),
        jira_provider=JiraProvider(),
    )
    prop = svc.propose(
        session=session,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
            severity=Severity.P1,
            assignee="oncall",
            title="Stage fixed cutoff",
            description="Concurrent approval CAS race test",
            target_repo="mahesh-mettireddy/causecall",
            target_jira_project="CC",
            expected_incident_revision=inc.revision,
        ),
    )

    async def _attempt_approve(idx: int):
        req = ProposalDecisionRequest(
            decision="approve",
            challenge_id=prop.challenge_id,
            expected_incident_revision=prop.incident_revision,
            expected_action_revision=prop.action_revision,
            expected_hash=prop.canonical_hash,
            client_request_id=f"race-req-{idx}",
            confirmation_phrase="approve remediation",
        )
        prop_out, op = svc.decide(session=session, proposal_id=prop.proposal_id, decision=req)
        if op is not None:
            op = await svc.execute_operation(session.tenant_id, op.operation_id)
        return prop_out, op

    results = await asyncio.gather(_attempt_approve(1), _attempt_approve(2), return_exceptions=True)
    successes = [r for r in results if not isinstance(r, BaseException)]
    conflicts = [r for r in results if isinstance(r, StoreConflictError)]

    assert len(successes) == 1
    assert len(conflicts) == 1
    assert len(sandbox.staged_ops) == 1
    assert successes[0][1].status == OperationStatus.COMPLETED


def test_stale_revision_hash_challenge_expiry_and_pr_alone_closure_gates(isolated_env) -> None:
    store, sandbox = isolated_env
    session, _ = create_demo_session(DemoSessionCreateRequest(mode="reviewer", reviewer_label="gates"), store)
    inc = _seed_verified_incident(store, session)
    svc = ActionService(store=store, sandbox_client=sandbox, github_provider=GitHubProvider(), jira_provider=JiraProvider())

    prop = svc.propose(
        session=session,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
            severity=Severity.P2,
            assignee="oncall",
            title="Test gate checks",
            description="Verify hash, challenge, revision, TTL, and phrase checks.",
            target_repo="mahesh-mettireddy/causecall",
            target_jira_project="CC",
            expected_incident_revision=inc.revision,
        ),
    )

    # Ambiguous voice confirmation ("yes") -> StoreValidationError (400)
    with pytest.raises(StoreValidationError):
        svc.decide(
            session=session,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="gate-ambig",
                confirmation_phrase="yes",
            ),
        )

    # Wrong expected_hash -> 409
    with pytest.raises(StoreConflictError):
        svc.decide(
            session=session,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash="0" * 64,
                client_request_id="gate-bad-hash",
                confirmation_phrase="approve remediation",
            ),
        )

    # Wrong challenge_id -> 409
    with pytest.raises(StoreConflictError):
        svc.decide(
            session=session,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id="CHG-wrongid",
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="gate-bad-chg",
                confirmation_phrase="approve remediation",
            ),
        )

    # Stale expected_incident_revision -> 409
    with pytest.raises(StoreConflictError):
        svc.decide(
            session=session,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision - 1,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="gate-stale-rev",
                confirmation_phrase="approve remediation",
            ),
        )

    # Expired proposal TTL -> 409
    expired_prop = prop.model_copy(
        update={
            "proposal_id": "PROP-expired",
            "challenge_id": "CHG-expired1",
            "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=60)).isoformat().replace("+00:00", "Z"),
        }
    )
    store.create_proposal(expired_prop)
    with pytest.raises(StoreConflictError):
        svc.decide(
            session=session,
            proposal_id=expired_prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=expired_prop.challenge_id,
                expected_incident_revision=expired_prop.incident_revision,
                expected_action_revision=expired_prop.action_revision,
                expected_hash=expired_prop.canonical_hash,
                client_request_id="gate-expired",
                confirmation_phrase="approve remediation",
            ),
        )


@pytest.mark.asyncio
async def test_pr_alone_cannot_resolve_incident_t21(isolated_env) -> None:
    store, sandbox = isolated_env
    session, _ = create_demo_session(DemoSessionCreateRequest(mode="reviewer", reviewer_label="pr"), store)
    inc = _seed_verified_incident(store, session)

    class _FakeGitHubPR(GitHubProvider):
        async def create_remediation_pr(self, **kwargs):
            from causecall.integrations.providers import ProviderResult

            return ProviderResult(
                provider="github_pr",
                external_id="42",
                external_url="https://github.com/mahesh-mettireddy/causecall/pull/42",
                verified_via_get=True,
            )

    svc = ActionService(
        store=store,
        sandbox_client=sandbox,
        github_provider=_FakeGitHubPR(),
        jira_provider=JiraProvider(),
    )
    pr_prop = svc.propose(
        session=session,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.CREATE_REMEDIATION_PR,
            severity=Severity.P1,
            assignee="oncall",
            title="Open remediation PR only",
            description="PR opened without fixed sandbox staging must not close incident.",
            target_repo="mahesh-mettireddy/causecall",
            target_jira_project="CC",
            expected_incident_revision=inc.revision,
        ),
    )
    _, op = svc.decide(
        session=session,
        proposal_id=pr_prop.proposal_id,
        decision=ProposalDecisionRequest(
            decision="approve",
            challenge_id=pr_prop.challenge_id,
            expected_incident_revision=pr_prop.incident_revision,
            expected_action_revision=pr_prop.action_revision,
            expected_hash=pr_prop.canonical_hash,
            client_request_id="pr-only-approve",
            confirmation_phrase="approve remediation",
        ),
    )
    assert op is not None
    op = await svc.execute_operation(session.tenant_id, op.operation_id)
    assert op.status == OperationStatus.COMPLETED

    with pytest.raises(ActionGateError) as exc_info:
        await svc.verify_and_close_incident(
            session=session,
            incident_id=inc.incident_id,
            req=VerifyCloseRequest(operation_id=op.operation_id, fresh_idempotency_key="reg-pr-only-1"),
        )
    assert exc_info.value.status_code == 409


def test_spoofed_artifact_and_sandbox_stage_secret_enforced(isolated_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Client-supplied artifact_id='fixed' before staging and unauthenticated /api/artifacts/stage are blocked."""
    with TestClient(app) as client:
        sess = _create_session(client, label="spoof")
        hdr = _auth_headers(sess)

        # Spoofed artifact_id="fixed" when active is "bad" -> rejected (503 wrapping sandbox 409)
        spoof_r = client.post(
            "/api/sandbox/transactions",
            headers=hdr,
            json={
                "amount_minor": 4500000,
                "transfer_type": "same_day",
                "clock_case": "early_morning_ist",
                "artifact_id": "fixed",
            },
        )
        assert spoof_r.status_code != 200

        # Normal bad transaction ignores any spoofed bad_sha field and uses attested runtime_sha
        ok_r = client.post(
            "/api/sandbox/transactions",
            headers=hdr,
            json={
                "amount_minor": 4500000,
                "transfer_type": "same_day",
                "clock_case": "early_morning_ist",
                "bad_sha": "deadbeef" * 5,
            },
        )
        assert ok_r.status_code == 200
        tx = ok_r.json()
        assert tx["runtime_sha"] == "1111111111111111111111111111111111111111"
        inc_detail = client.get(f"/api/incidents/{tx['incident_id']}", headers=hdr).json()
        assert inc_detail["incident"]["bad_sha"] == "1111111111111111111111111111111111111111"

    # Sandbox /api/artifacts/stage without X-Sandbox-Secret -> 401
    monkeypatch.setenv("SANDBOX_SHARED_SECRET", "sandbox-shared-test-secret")
    monkeypatch.setenv("SANDBOX_SQLITE_PATH", str(tmp_path / "sandbox_sec.db"))
    monkeypatch.setenv("SANDBOX_LOGS_PATH", str(tmp_path / "sandbox_logs.jsonl"))
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    if str(_DEMO_APP_DIR) not in sys.path:
        sys.path.insert(0, str(_DEMO_APP_DIR))
    from app.main import app as sandbox_app  # type: ignore[import]

    with TestClient(sandbox_app) as sb_client:
        unauth_stage = sb_client.post("/api/artifacts/stage", json={"artifact_id": "fixed", "operation_id": "OP-1"})
        assert unauth_stage.status_code == 401
        bad_stage = sb_client.post(
            "/api/artifacts/stage",
            headers={"X-Sandbox-Secret": "wrong-secret"},
            json={"artifact_id": "fixed", "operation_id": "OP-1"},
        )
        assert bad_stage.status_code == 401
        good_stage = sb_client.post(
            "/api/artifacts/stage",
            headers={"X-Sandbox-Secret": "sandbox-shared-test-secret"},
            json={"artifact_id": "fixed", "operation_id": "OP-1"},
        )
        assert good_stage.status_code == 200


# ---------------------------------------------------------------------------
# 5. PIIGuard Scrubbing Across Transaction / Incident / Turn / Audit / Handover (T18)
# ---------------------------------------------------------------------------

def test_piiguard_scrubs_canary_secrets_and_pii_across_incident_lifecycle(isolated_env) -> None:
    email_canary = "alice.canary@example.com"
    phone_canary = "+91 9876543210"
    key_canary = "sk-" + "syntheticcanary1234567890abcdef"
    pan_canary = "ABCDE1234F"
    aadhaar_canary = "1234 5678 9012"

    with TestClient(app) as client:
        sess = _create_session(client, label="pii")
        hdr = _auth_headers(sess)

        inc_r = client.post(
            "/api/incidents",
            headers=hdr,
            json={
                "title": f"Transfer failed for {email_canary} PAN {pan_canary}",
                "description": f"Phone {phone_canary}, Aadhaar {aadhaar_canary}, key {key_canary}",
            },
        )
        assert inc_r.status_code == 201
        inc = inc_r.json()
        inc_id = inc["incident_id"]

        turn_r = client.post(
            f"/api/incidents/{inc_id}/turns",
            headers=hdr,
            json={
                "message": f"Investigate for {email_canary} key {key_canary} PAN {pan_canary}",
                "expected_revision": inc["revision"],
                "client_request_id": "pii-turn-1",
                "modality": "text",
            },
        )
        assert turn_r.status_code == 200

        audit_r = client.get(f"/api/incidents/{inc_id}/audit", headers=hdr)
        handover_r = client.get(f"/api/incidents/{inc_id}/handover", headers=hdr)
        assert audit_r.status_code == 200
        assert handover_r.status_code == 200

        combined = json.dumps(
            {
                "inc": inc,
                "turn": turn_r.json(),
                "audit": audit_r.json(),
                "handover": handover_r.json(),
            }
        )
        for canary in (email_canary, "9876543210", key_canary, pan_canary, aadhaar_canary):
            assert canary not in combined


# ---------------------------------------------------------------------------
# 6. Local Deterministic Latency Sample N=5 (T14)
# ---------------------------------------------------------------------------

def test_local_latency_benchmark_sample_n5(isolated_env, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Measure N=5 deterministic requests against Sandbox + CauseCall API (local synthetic sample)."""
    monkeypatch.setenv("SANDBOX_SQLITE_PATH", str(tmp_path / "sb_lat.db"))
    monkeypatch.setenv("SANDBOX_LOGS_PATH", str(tmp_path / "sb_lat.jsonl"))
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    if str(_DEMO_APP_DIR) not in sys.path:
        sys.path.insert(0, str(_DEMO_APP_DIR))
    from app.main import app as sandbox_app  # type: ignore[import]

    sandbox_samples_ms: list[float] = []
    api_turn_samples_ms: list[float] = []

    with TestClient(sandbox_app) as sb_client, TestClient(app) as api_client:
        sess = _create_session(api_client, label="lat")
        hdr = _auth_headers(sess)

        for i in range(5):
            t0 = time.perf_counter()
            r_sb = sb_client.post(
                "/api/sandbox/transactions",
                json={
                    "amount_minor": 4500000 + i * 100,
                    "transfer_type": "same_day",
                    "clock_case": "early_morning_ist",
                    "idempotency_key": f"lat-sb-{i}",
                },
            )
            sandbox_samples_ms.append((time.perf_counter() - t0) * 1000.0)
            assert r_sb.status_code == 400

            r_tx = api_client.post(
                "/api/sandbox/transactions",
                headers=hdr,
                json={
                    "amount_minor": 4500000 + i * 100,
                    "transfer_type": "same_day",
                    "clock_case": "early_morning_ist",
                    "idempotency_key": f"lat-api-{i}",
                },
            )
            assert r_tx.status_code == 200
            inc_id = r_tx.json()["incident_id"]
            inc_rev = api_client.get(f"/api/incidents/{inc_id}", headers=hdr).json()["incident"]["revision"]

            t1 = time.perf_counter()
            r_turn = api_client.post(
                f"/api/incidents/{inc_id}/turns",
                headers=hdr,
                json={
                    "message": "Check cutoff logs and runtime SHA",
                    "expected_revision": inc_rev,
                    "client_request_id": f"lat-turn-{i}",
                    "modality": "text",
                },
            )
            api_turn_samples_ms.append((time.perf_counter() - t1) * 1000.0)
            assert r_turn.status_code == 200

    assert len(sandbox_samples_ms) == 5
    assert len(api_turn_samples_ms) == 5
    assert statistics.median(sandbox_samples_ms) < 2000.0
    assert statistics.median(api_turn_samples_ms) < 15000.0  # SRD S04 investigation target <15s
