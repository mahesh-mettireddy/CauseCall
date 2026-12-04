"""Comprehensive tests for CauseCall Workstream B (Auth, Durable Store, Providers, ActionService, LangGraph, MCP, A2A)."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from api.a2a import router as a2a_router
from api.causecall_routes import router as causecall_router
from causecall.action_service import ActionGateError, ActionService
from causecall.auth import CSRF_HEADER_NAME, SESSION_TOKEN_HEADER, create_demo_session
from causecall.contracts import (
    ActionKind,
    DemoSessionCreateRequest,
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
    TurnRequest,
    VerifyCloseRequest,
)
from causecall.integrations.providers import (
    BlockedUnconfiguredError,
    GitHubProvider,
    JiraProvider,
)
from causecall.knowledge import index_verified_summary, search_knowledge, search_runbooks
from causecall.ports import SandboxClient
from causecall.store import (
    FirestoreStateStore,
    SQLiteStateStore,
    StoreConflictError,
    StoreValidationError,
    set_state_store,
)
from causecall.tool_registry import ToolRegistry, get_mcp_asgi_app
from causecall.workflow import CauseCallWorkflow, TurnCoordinator
from engine.schemas import PolicyAction, ReportOutput, Severity, TicketClass


# ---------------------------------------------------------------------------
# Test Doubles: Fake SandboxClient & Fake Firestore Client
# ---------------------------------------------------------------------------

class FakeSandboxClient(SandboxClient):
    def __init__(self, *, regression_pass: bool = True, fail_tx: bool = True) -> None:
        self.regression_pass = regression_pass
        self.fail_tx = fail_tx
        self.staged: list[tuple[str, str]] = []
        self.logs: list[dict[str, Any]] = [
            {
                "log_id": "LOG-SBX-1",
                "ts": "2026-10-07T19:00:00Z",
                "service": "transfers",
                "level": "ERROR",
                "trace_id": "tr-sbx-001",
                "message": "CutoffExceededException: Transfer rejected at utc hour 19 (00:30 IST)",
            }
        ]

    async def health(self) -> dict[str, Any]:
        return {"status": "ok", "service": "transfers-sandbox"}

    async def execute_transaction(self, req: SandboxTransferRequest) -> SandboxTransactionResult:
        art = req.artifact_id or "bad"
        should_fail = self.fail_tx and art == "bad" and req.clock_case == "early_morning_ist"
        return SandboxTransactionResult(
            ok=not should_fail,
            status="FAILED" if should_fail else "COMPLETED",
            http_status=400 if should_fail else 200,
            transfer_id="TXN-SBX-101" if should_fail else "TXN-SBX-102",
            trace_id="tr-sbx-001" if should_fail else "tr-sbx-002",
            amount_minor=req.amount_minor,
            fee_minor=0 if should_fail else (req.amount_minor * 125) // 10000,
            transfer_type=req.transfer_type,
            tier=req.tier,
            artifact_id=art,
            runtime_sha="badsha1111111111111111111111111111111111" if art == "bad" else "fixsha2222222222222222222222222222222222",
            evaluated_clock_utc="2026-10-07T19:00:00Z",
            evaluated_clock_ist="2026-10-08T00:30:00+05:30",
            error_code="CUTOFF_EXCEEDED" if should_fail else None,
            error_message="Cutoff 16:00 exceeded in app/transfers/cutoff.py" if should_fail else None,
            culprit_file="app/transfers/cutoff.py" if should_fail else None,
            culprit_line=24 if should_fail else None,
            log_ids=["LOG-SBX-1"] if should_fail else [],
        )

    async def query_logs(self, *, trace_id: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]:
        if trace_id:
            return [l for l in self.logs if l.get("trace_id") == trace_id][:limit]
        return self.logs[:limit]

    async def get_transaction(self, transfer_id: str) -> Optional[dict[str, Any]]:
        return {"transfer_id": transfer_id, "status": "FAILED", "amount_minor": 4500000}

    async def get_revision(self, artifact_id: str = "bad") -> dict[str, Any]:
        return {
            "artifact_id": artifact_id,
            "runtime_sha": "badsha1111111111111111111111111111111111" if artifact_id == "bad" else "fixsha2222222222222222222222222222222222",
            "staged_operation_id": self.staged[-1][1] if (artifact_id == "fixed" and self.staged) else None,
        }

    async def run_regression(self, req: SandboxRegressionRequest) -> SandboxRegressionResult:
        return SandboxRegressionResult(
            passed=self.regression_pass,
            artifact_id=req.artifact_id,
            runtime_sha="fixsha2222222222222222222222222222222222",
            pytest_passed=self.regression_pass,
            pytest_summary="12 passed" if self.regression_pass else "1 failed: test_cutoff_ist",
            before_outcome={"ok": False, "error_code": "CUTOFF_EXCEEDED"},
            after_outcome={"ok": self.regression_pass, "status": "COMPLETED" if self.regression_pass else "FAILED"},
            same_input_verified=self.regression_pass,
            trace_id="tr-reg-999",
            ledger_record={"amount_minor": req.baseline_input.amount_minor, "idempotency_key": req.fresh_idempotency_key},
            verified_at="2026-10-07T19:10:00Z",
        )

    async def stage_artifact(self, artifact_id: str, operation_id: str) -> dict[str, Any]:
        self.staged.append((artifact_id, operation_id))
        return {
            "artifact_id": artifact_id,
            "runtime_sha": "fixsha2222222222222222222222222222222222",
            "staged_operation_id": operation_id,
        }


class _FakeSnap:
    def __init__(self, doc_id: str, data: Optional[dict[str, Any]]) -> None:
        self.id = doc_id
        self._data = data

    @property
    def exists(self) -> bool:
        return self._data is not None

    def to_dict(self) -> Optional[dict[str, Any]]:
        return dict(self._data) if self._data is not None else None


class _FakeTransaction:
    def __init__(self, db: "FakeFirestoreDB") -> None:
        self._db = db
        self._max_attempts = 1
        self._read_only = False
        self._id: Optional[bytes] = None
        self._ops: list[tuple[str, str, dict[str, Any]]] = []

    def _clean_up(self) -> None:
        self._ops.clear()

    def _begin(self, retry_id: Any = None) -> None:
        self._id = b"fake-txn-id"

    def set(self, ref: "_FakeDocRef", data: dict[str, Any]) -> None:
        self._ops.append(("set", ref.path, dict(data)))

    def create(self, ref: "_FakeDocRef", data: dict[str, Any]) -> None:
        self._ops.append(("create", ref.path, dict(data)))

    def update(self, ref: "_FakeDocRef", data: dict[str, Any]) -> None:
        self._ops.append(("update", ref.path, dict(data)))

    def _commit(self) -> None:
        for op, path, data in self._ops:
            if op == "create" and path in self._db.docs:
                raise ValueError(f"Document already exists: {path}")
        for op, path, data in self._ops:
            if op == "update":
                cur = dict(self._db.docs.get(path) or {})
                cur.update(data)
                self._db.docs[path] = cur
            else:
                self._db.docs[path] = dict(data)
        self._ops.clear()

    def _rollback(self) -> None:
        self._ops.clear()


class _FakeQuery:
    def __init__(self, db: "FakeFirestoreDB", prefix: str, order_field: Optional[str] = None) -> None:
        self._db = db
        self._prefix = prefix
        self._order_field = order_field

    def order_by(self, field: str) -> "_FakeQuery":
        return _FakeQuery(self._db, self._prefix, order_field=field)

    def stream(self) -> list[_FakeSnap]:
        snaps: list[_FakeSnap] = []
        for path, val in self._db.docs.items():
            if path.startswith(self._prefix + "/"):
                rest = path[len(self._prefix) + 1 :]
                if "/" not in rest:
                    snaps.append(_FakeSnap(rest, val))
        if self._order_field:
            snaps.sort(key=lambda s: (s.to_dict() or {}).get(self._order_field, 0))
        return snaps


class _FakeColRef:
    def __init__(self, db: "FakeFirestoreDB", path: str) -> None:
        self._db = db
        self.path = path

    def document(self, doc_id: str) -> "_FakeDocRef":
        return _FakeDocRef(self._db, f"{self.path}/{doc_id}", doc_id)

    def order_by(self, field: str) -> _FakeQuery:
        return _FakeQuery(self._db, self.path, order_field=field)

    def stream(self) -> list[_FakeSnap]:
        return _FakeQuery(self._db, self.path).stream()


class _FakeDocRef:
    def __init__(self, db: "FakeFirestoreDB", path: str, doc_id: str) -> None:
        self._db = db
        self.path = path
        self.id = doc_id

    def collection(self, name: str) -> _FakeColRef:
        return _FakeColRef(self._db, f"{self.path}/{name}")

    def get(self, transaction: Any = None) -> _FakeSnap:
        return _FakeSnap(self.id, self._db.docs.get(self.path))

    def set(self, data: dict[str, Any]) -> None:
        self._db.docs[self.path] = dict(data)


class FakeFirestoreDB:
    def __init__(self) -> None:
        self.docs: dict[str, dict[str, Any]] = {}

    def collection(self, name: str) -> _FakeColRef:
        return _FakeColRef(self, name)

    def transaction(self) -> _FakeTransaction:
        return _FakeTransaction(self)


def _make_verified_incident(store: SQLiteStateStore | FirestoreStateStore, tenant_id: str, actor_id: str) -> IncidentRecord:
    now = "2026-10-07T19:00:00Z"
    inc = IncidentRecord(
        incident_id=f"INC-{tenant_id[-4:]}-1",
        tenant_id=tenant_id,
        actor_id=actor_id,
        trace_id="tr-sbx-001",
        transfer_id="TXN-SBX-101",
        bad_sha="badsha1111111111111111111111111111111111",
        status=IncidentStatus.ROOT_CAUSE_VERIFIED,
        revision=2,
        severity=Severity.P1,
        ticket_class=TicketClass.CODE_DEFECT,
        owner_team="team-payments",
        title="Same-day transfer rejected after 16:00 UTC",
        description="Cutoff check compares UTC instead of Asia/Kolkata",
        signature="CUTOFF_EXCEEDED:app/transfers/cutoff.py:same_day:early_morning_ist",
        culprit_files=["app/transfers/cutoff.py"],
        policy_action=PolicyAction.CONCLUDE,
        trust_score=0.88,
        verified_report_ref="INV-TEST-001",
        last_transaction={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "tier": "standard",
            "clock_case": "early_morning_ist",
            "idempotency_key": "idem-baseline-1",
        },
        detected_at=now,
        updated_at=now,
    )
    return store.create_incident(inc)


def _build_test_app(store: SQLiteStateStore, sandbox: Optional[SandboxClient] = None, github: Any = None, jira: Any = None) -> FastAPI:
    app = FastAPI()
    app.include_router(causecall_router)
    app.include_router(a2a_router)
    app.state.causecall_store = store
    if sandbox is not None:
        app.state.sandbox_client = sandbox
    if github is not None:
        app.state.github_provider = github
    if jira is not None:
        app.state.jira_provider = jira
    return app


def _make_mock_providers(*, timeout_first_issue_post: bool = False) -> tuple[GitHubProvider, JiraProvider, dict[str, int]]:
    counters = {"gh_issue_post": 0, "gh_pr_post": 0, "jira_post": 0}
    gh_issues: dict[int, dict[str, Any]] = {}
    gh_prs: dict[int, dict[str, Any]] = {}
    gh_branches: dict[str, str] = {"main": "base000000000000000000000000000000000000"}
    jira_issues: dict[str, dict[str, Any]] = {}

    def gh_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "POST" and path == "/repos/org/sandbox/issues":
            counters["gh_issue_post"] += 1
            body = json.loads(request.content.decode("utf-8"))
            num = 10 + counters["gh_issue_post"]
            issue = {
                "number": num,
                "html_url": f"https://github.com/org/sandbox/issues/{num}",
                "title": body["title"],
                "body": body["body"],
            }
            gh_issues[num] = issue
            if timeout_first_issue_post and counters["gh_issue_post"] == 1:
                raise httpx.ReadTimeout("Simulated network drop after GitHub accepted POST", request=request)
            return httpx.Response(201, json=issue)

        if request.method == "GET" and path.startswith("/repos/org/sandbox/issues/"):
            num = int(path.rsplit("/", 1)[-1])
            if num in gh_issues:
                return httpx.Response(200, json=gh_issues[num])
            return httpx.Response(404, json={"message": "Not Found"})

        if request.method == "GET" and path == "/search/issues":
            q = request.url.params.get("q", "")
            items = [v for v in list(gh_issues.values()) + list(gh_prs.values()) if any(tok in v["body"] for tok in q.split('"') if tok.startswith("cc-op-"))]
            return httpx.Response(200, json={"items": items})

        if request.method == "GET" and path == "/repos/org/sandbox/issues":
            return httpx.Response(200, json=list(gh_issues.values()))

        if request.method == "GET" and path.startswith("/repos/org/sandbox/git/ref/heads/"):
            branch = path.split("/heads/", 1)[-1]
            if branch in gh_branches:
                return httpx.Response(200, json={"object": {"sha": gh_branches[branch]}})
            return httpx.Response(404, json={"message": "Not Found"})

        if request.method == "POST" and path == "/repos/org/sandbox/git/refs":
            body = json.loads(request.content.decode("utf-8"))
            branch = body["ref"].replace("refs/heads/", "")
            gh_branches[branch] = body["sha"]
            return httpx.Response(201, json={"ref": body["ref"]})

        if request.method == "GET" and "/contents/" in path:
            return httpx.Response(404, json={"message": "New file"})

        if request.method == "PUT" and "/contents/" in path:
            return httpx.Response(201, json={"commit": {"sha": "commit111"}})

        if request.method == "POST" and path == "/repos/org/sandbox/pulls":
            counters["gh_pr_post"] += 1
            body = json.loads(request.content.decode("utf-8"))
            num = 50 + counters["gh_pr_post"]
            pr = {
                "number": num,
                "state": "open",
                "html_url": f"https://github.com/org/sandbox/pull/{num}",
                "head": {"ref": body["head"]},
                "base": {"ref": body["base"]},
                "body": body["body"],
            }
            gh_prs[num] = pr
            return httpx.Response(201, json=pr)

        if request.method == "GET" and path.startswith("/repos/org/sandbox/pulls/"):
            num = int(path.rsplit("/", 1)[-1])
            if num in gh_prs:
                return httpx.Response(200, json=gh_prs[num])
            return httpx.Response(404, json={"message": "Not Found"})

        if request.method == "GET" and path == "/repos/org/sandbox/pulls":
            return httpx.Response(200, json=list(gh_prs.values()))

        return httpx.Response(404, json={"path": path})

    def jira_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "GET" and path == "/rest/api/3/user/search":
            return httpx.Response(200, json=[{"accountId": "acc-123", "displayName": "Oncall"}])
        if request.method == "POST" and path == "/rest/api/3/issue":
            counters["jira_post"] += 1
            key = f"CC-{100 + counters['jira_post']}"
            body = json.loads(request.content.decode("utf-8"))
            jira_issues[key] = {"key": key, "fields": body["fields"]}
            return httpx.Response(201, json={"id": str(1000 + counters["jira_post"]), "key": key})
        if request.method == "GET" and path.startswith("/rest/api/3/issue/"):
            key = path.rsplit("/", 1)[-1]
            if key in jira_issues:
                return httpx.Response(200, json=jira_issues[key])
            return httpx.Response(404, json={})
        if request.method == "GET" and path in {"/rest/api/3/search/jql", "/rest/api/3/search"}:
            return httpx.Response(200, json={"issues": list(jira_issues.values())})
        return httpx.Response(404, json={})

    gh = GitHubProvider(
        token="ghp_testtoken1234567890",
        allowed_repos={"org/sandbox"},
        base_branch="main",
        transport=httpx.MockTransport(gh_handler),
    )
    jira = JiraProvider(
        base_url="https://causecall.atlassian.net",
        project="CC",
        email="bot@example.com",
        api_token="jira-tok",
        allowed_projects={"CC"},
        transport=httpx.MockTransport(jira_handler),
    )
    return gh, jira, counters


# ---------------------------------------------------------------------------
# 1. SQLite persistence across restart
# ---------------------------------------------------------------------------

def test_sqlite_persistence_across_restart(tmp_path: Path) -> None:
    db_path = tmp_path / "causecall_restart.db"
    store1 = SQLiteStateStore(db_path)
    session, _ = create_demo_session(DemoSessionCreateRequest(reviewer_label="alice"), store1)
    inc = _make_verified_incident(store1, session.tenant_id, session.actor_id)
    ev1 = store1.append_event(session.tenant_id, inc.incident_id, "turn_started", inc.revision, {"msg": "hi"})
    ev2 = store1.append_event(session.tenant_id, inc.incident_id, "report_ready", inc.revision, {"ok": True})
    assert (ev1.seq, ev2.seq) == (1, 2)

    svc = ActionService(store=store1, sandbox_client=FakeSandboxClient())
    prop = svc.propose(
        session=session,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
            severity=Severity.P1,
            assignee="oncall",
            title="Stage fixed cutoff",
            description="Apply ZoneInfo fix",
            target_repo="org/sandbox",
            target_jira_project="CC",
            expected_incident_revision=inc.revision,
        ),
    )
    _, op = svc.decide(
        session=session,
        proposal_id=prop.proposal_id,
        decision=ProposalDecisionRequest(
            decision="approve",
            challenge_id=prop.challenge_id,
            expected_incident_revision=prop.incident_revision,
            expected_action_revision=prop.action_revision,
            expected_hash=prop.canonical_hash,
            client_request_id="req-persist-1",
            confirmation_phrase="confirm approve",
        ),
    )
    assert op is not None
    store1.close()

    # Restart with fresh store instance on same SQLite file
    store2 = SQLiteStateStore(db_path)
    try:
        assert store2.get_session(session.session_id) is not None
        loaded_inc = store2.get_incident(session.tenant_id, inc.incident_id)
        assert loaded_inc is not None and loaded_inc.status == IncidentStatus.EXECUTING
        loaded_events = store2.list_events(session.tenant_id, inc.incident_id, after_seq=1)
        assert [e.seq for e in loaded_events] == [2, 3, 4, 5] or len(loaded_events) >= 2
        loaded_prop = store2.get_proposal(session.tenant_id, prop.proposal_id)
        assert loaded_prop is not None and loaded_prop.status == "approved"
        loaded_op = store2.get_operation(session.tenant_id, op.operation_id)
        assert loaded_op is not None and loaded_op.approval_id == op.approval_id
        assert store2.verify_tenant_audit_chain(session.tenant_id)["valid"] is True
    finally:
        store2.close()


# ---------------------------------------------------------------------------
# 2. 10x concurrent approval race (1 succeeds, 9 fail 409)
# ---------------------------------------------------------------------------

async def test_ten_x_concurrent_approval_race_exactly_one_wins(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "race.db")
    try:
        session, _ = create_demo_session(DemoSessionCreateRequest(), store)
        inc = _make_verified_incident(store, session.tenant_id, session.actor_id)
        svc = ActionService(store=store, sandbox_client=FakeSandboxClient())
        prop = svc.propose(
            session=session,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
                severity=Severity.P1,
                assignee="oncall",
                title="Stage fixed cutoff",
                description="Apply ZoneInfo fix",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=inc.revision,
            ),
        )

        async def _try_approve(idx: int) -> tuple[bool, Any]:
            try:
                res_prop, res_op = await asyncio.to_thread(
                    svc.decide,
                    session=session,
                    proposal_id=prop.proposal_id,
                    decision=ProposalDecisionRequest(
                        decision="approve",
                        challenge_id=prop.challenge_id,
                        expected_incident_revision=prop.incident_revision,
                        expected_action_revision=prop.action_revision,
                        expected_hash=prop.canonical_hash,
                        client_request_id=f"race-req-{idx}",
                        confirmation_phrase="confirm approve",
                    ),
                )
                return True, res_op
            except StoreConflictError as exc:
                return False, exc

        outcomes = await asyncio.gather(*[_try_approve(i) for i in range(10)])
        wins = [o for o in outcomes if o[0] is True]
        conflicts = [o for o in outcomes if o[0] is False]
        assert len(wins) == 1
        assert len(conflicts) == 9
        assert all(err.status_code == 409 for _, err in conflicts)
        assert len(store.list_operations(session.tenant_id, inc.incident_id)) == 1
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 3. Crash-after-provider-accept marker reconciliation & BLOCKED_UNCONFIGURED
# ---------------------------------------------------------------------------

async def test_crash_after_provider_accept_reconciles_without_duplicate_post(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "reconcile.db")
    try:
        session, _ = create_demo_session(DemoSessionCreateRequest(), store)
        inc = _make_verified_incident(store, session.tenant_id, session.actor_id)
        gh, jira, counters = _make_mock_providers(timeout_first_issue_post=True)
        svc = ActionService(store=store, sandbox_client=FakeSandboxClient(), github_provider=gh, jira_provider=jira)

        prop = svc.propose(
            session=session,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.CREATE_GITHUB_ISSUE,
                severity=Severity.P1,
                assignee="oncall",
                title="Cutoff UTC defect",
                description="Track UTC vs IST defect",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=inc.revision,
            ),
        )
        _, op = svc.decide(
            session=session,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="req-crash-1",
            ),
        )
        assert op is not None

        # First run simulates network timeout right after GitHub accepted POST
        first_exec = await svc.execute_operation(session.tenant_id, op.operation_id)
        assert first_exec.effects["github_issue"] == EffectStatus.UNKNOWN
        assert first_exec.status == OperationStatus.UNKNOWN
        assert counters["gh_issue_post"] == 1

        # Recovery/retry reconciles via marker lookup + GET readback -> ZERO duplicate POST
        reconciled = await svc.execute_operation(session.tenant_id, op.operation_id)
        assert reconciled.effects["github_issue"] == EffectStatus.VERIFIED
        assert reconciled.status == OperationStatus.COMPLETED
        assert counters["gh_issue_post"] == 1
        verified_rcpts = [r for r in reconciled.receipts if r.status == EffectStatus.VERIFIED]
        assert len(verified_rcpts) == 1
        assert verified_rcpts[0].verified_via_get is True
        assert verified_rcpts[0].external_id == "GH-11"
    finally:
        store.close()


async def test_unconfigured_providers_fail_honestly_with_blocked_unconfigured(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for var in ("GITHUB_TOKEN", "JIRA_BASE_URL", "JIRA_PROJECT", "JIRA_EMAIL", "JIRA_API_TOKEN"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("GITHUB_SANDBOX_REPO", "org/sandbox")

    gh = GitHubProvider(token="", allowed_repos={"org/sandbox"})
    with pytest.raises(BlockedUnconfiguredError, match="BLOCKED_UNCONFIGURED"):
        await gh.create_issue(repo="org/sandbox", title="t", body="b", request_marker="m1")

    jira = JiraProvider(base_url="", project="", email="", api_token="")
    with pytest.raises(BlockedUnconfiguredError, match="BLOCKED_UNCONFIGURED"):
        await jira.create_issue(project="CC", summary="s", description="d", request_marker="m2")


# ---------------------------------------------------------------------------
# 4. Edit / Reject / Expiry / Ambiguous speech gates
# ---------------------------------------------------------------------------

def test_edit_reject_expiry_and_ambiguous_speech_gates(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "gates.db")
    try:
        session, _ = create_demo_session(DemoSessionCreateRequest(), store)
        inc = _make_verified_incident(store, session.tenant_id, session.actor_id)
        svc = ActionService(store=store, sandbox_client=FakeSandboxClient())

        prop1 = svc.propose(
            session=session,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
                severity=Severity.P2,
                assignee="oncall-a",
                title="Initial proposal",
                description="Initial description",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=inc.revision,
            ),
        )

        # 1. Ambiguous phrases MUST be rejected
        for phrase in ("yes", "maybe", "ok", "sure", "hold on"):
            with pytest.raises(StoreValidationError):
                svc.decide(
                    session=session,
                    proposal_id=prop1.proposal_id,
                    decision=ProposalDecisionRequest(
                        decision="approve",
                        challenge_id=prop1.challenge_id,
                        expected_incident_revision=prop1.incident_revision,
                        expected_action_revision=prop1.action_revision,
                        expected_hash=prop1.canonical_hash,
                        client_request_id=f"amb-{phrase}",
                        confirmation_phrase=phrase,
                    ),
                )

        # 2. Edit creates NEW ProposalRecord (action_revision += 1) and NEVER executes
        prop2, op_after_edit = svc.decide(
            session=session,
            proposal_id=prop1.proposal_id,
            decision=ProposalDecisionRequest(
                decision="edit",
                challenge_id=prop1.challenge_id,
                expected_incident_revision=prop1.incident_revision,
                expected_action_revision=prop1.action_revision,
                expected_hash=prop1.canonical_hash,
                client_request_id="edit-1",
                edits={"severity": "P1", "assignee": "oncall-b"},
            ),
        )
        assert op_after_edit is None
        assert prop2.proposal_id != prop1.proposal_id
        assert prop2.action_revision == 2
        assert prop2.canonical_hash != prop1.canonical_hash
        assert prop2.challenge_id != prop1.challenge_id
        assert store.get_proposal(session.tenant_id, prop1.proposal_id).status == "edited"
        assert store.list_operations(session.tenant_id, inc.incident_id) == []

        # Old challenge cannot be approved after edit
        with pytest.raises(StoreConflictError):
            svc.decide(
                session=session,
                proposal_id=prop1.proposal_id,
                decision=ProposalDecisionRequest(
                    decision="approve",
                    challenge_id=prop1.challenge_id,
                    expected_incident_revision=prop1.incident_revision,
                    expected_action_revision=prop1.action_revision,
                    expected_hash=prop1.canonical_hash,
                    client_request_id="replay-old",
                ),
            )

        # 3. Reject invalidates prop2
        rejected_p2, op_rej = svc.decide(
            session=session,
            proposal_id=prop2.proposal_id,
            decision=ProposalDecisionRequest(
                decision="reject",
                challenge_id=prop2.challenge_id,
                expected_incident_revision=prop2.incident_revision,
                expected_action_revision=prop2.action_revision,
                expected_hash=prop2.canonical_hash,
                client_request_id="rej-1",
                reason="Wait for more verification",
            ),
        )
        assert op_rej is None
        assert rejected_p2.status == "rejected"

        # 4. Expired proposal cannot be approved
        latest_inc = store.get_incident(session.tenant_id, inc.incident_id)
        short_svc = ActionService(store=store, sandbox_client=FakeSandboxClient(), proposal_ttl_seconds=30)
        prop3 = short_svc.propose(
            session=session,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
                severity=Severity.P1,
                assignee="oncall-b",
                title="Short TTL proposal",
                description="Will expire",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=latest_inc.revision,
            ),
        )
        future_iso = (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat().replace("+00:00", "Z")
        with pytest.raises(StoreConflictError, match="expired"):
            store.process_proposal_decision_cas(
                tenant_id=session.tenant_id,
                actor_id=session.actor_id,
                session_id=session.session_id,
                proposal_id=prop3.proposal_id,
                decision=ProposalDecisionRequest(
                    decision="approve",
                    challenge_id=prop3.challenge_id,
                    expected_incident_revision=prop3.incident_revision,
                    expected_action_revision=prop3.action_revision,
                    expected_hash=prop3.canonical_hash,
                    client_request_id="exp-1",
                ),
                now_iso=future_iso,
            )
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 5. Closure blocked on PR-only or failing regression; full composite succeeds
# ---------------------------------------------------------------------------

async def test_closure_blocked_on_pr_only_and_failing_regression_then_passes_composite(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "closure.db")
    try:
        session, _ = create_demo_session(DemoSessionCreateRequest(), store)
        inc = _make_verified_incident(store, session.tenant_id, session.actor_id)
        gh, jira, _ = _make_mock_providers()

        # Case A: PR-only cannot close incident
        failing_sbx = FakeSandboxClient(regression_pass=False)
        svc = ActionService(store=store, sandbox_client=failing_sbx, github_provider=gh, jira_provider=jira)
        pr_prop = svc.propose(
            session=session,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.CREATE_REMEDIATION_PR,
                severity=Severity.P1,
                assignee="oncall",
                title="Fix cutoff timezone",
                description="Switch UTC to Asia/Kolkata",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=inc.revision,
            ),
        )
        _, pr_op = svc.decide(
            session=session,
            proposal_id=pr_prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=pr_prop.challenge_id,
                expected_incident_revision=pr_prop.incident_revision,
                expected_action_revision=pr_prop.action_revision,
                expected_hash=pr_prop.canonical_hash,
                client_request_id="pr-only-1",
            ),
        )
        pr_exec = await svc.execute_operation(session.tenant_id, pr_op.operation_id)
        assert pr_exec.effects["github_pr"] == EffectStatus.VERIFIED
        assert store.get_incident(session.tenant_id, inc.incident_id).status != IncidentStatus.RESOLVED

        with pytest.raises(ActionGateError, match="PR opened"):
            await svc.verify_and_close_incident(
                session=session,
                incident_id=inc.incident_id,
                req=VerifyCloseRequest(operation_id=pr_exec.operation_id),
            )

        # Case B: Composite remediation with FAILING regression blocks closure
        cur_inc = store.get_incident(session.tenant_id, inc.incident_id)
        comp_prop = svc.propose(
            session=session,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.COMPOSITE_REMEDIATION,
                severity=Severity.P1,
                assignee="oncall",
                title="Full composite remediation",
                description="Issue + Jira + PR + stage fixed",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=cur_inc.revision,
            ),
        )
        _, comp_op = svc.decide(
            session=session,
            proposal_id=comp_prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=comp_prop.challenge_id,
                expected_incident_revision=comp_prop.incident_revision,
                expected_action_revision=comp_prop.action_revision,
                expected_hash=comp_prop.canonical_hash,
                client_request_id="comp-1",
            ),
        )
        comp_exec = await svc.execute_operation(session.tenant_id, comp_op.operation_id)
        assert comp_exec.status == OperationStatus.COMPLETED
        assert all(st == EffectStatus.VERIFIED for st in comp_exec.effects.values())

        with pytest.raises(ActionGateError, match="did not pass"):
            await svc.verify_and_close_incident(
                session=session,
                incident_id=inc.incident_id,
                req=VerifyCloseRequest(operation_id=comp_exec.operation_id, fresh_idempotency_key="retest-fail-1"),
            )
        assert store.get_incident(session.tenant_id, inc.incident_id).status != IncidentStatus.RESOLVED

        # Case C: Fixed regression passes -> incident closes to RESOLVED & indexes tenant knowledge
        failing_sbx.regression_pass = True
        resolved_inc, ver = await svc.verify_and_close_incident(
            session=session,
            incident_id=inc.incident_id,
            req=VerifyCloseRequest(operation_id=comp_exec.operation_id, fresh_idempotency_key="retest-pass-2"),
        )
        assert resolved_inc.status == IncidentStatus.RESOLVED
        assert resolved_inc.fixed_sha == ver.runtime_sha
        assert ver.passed is True

        # Knowledge memory strictly scoped to this tenant and requires_revalidation=True
        mem = search_knowledge(store, tenant_id=session.tenant_id, query="cutoff timezone")
        assert any(h["requires_revalidation"] is True and h["standalone_causal_proof"] is False for h in mem["hits"])
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 6. Cross-tenant IDOR, Auth, CSRF, Origin, SSE Last-Event-ID replay
# ---------------------------------------------------------------------------

def test_auth_csrf_origin_sse_replay_and_cross_tenant_idor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CAUSECALL_REVIEWER_ACCESS_CODE", "secret-reviewer-code")
    monkeypatch.setenv("CAUSECALL_CORS_ORIGINS", "http://localhost:5173")
    store = SQLiteStateStore(tmp_path / "idor.db")
    try:
        sbx = FakeSandboxClient()
        app = _build_test_app(store, sandbox=sbx)

        # Guest cannot mutate (wrong access code -> guest_readonly)
        guest_client = TestClient(app)
        g_resp = guest_client.post("/api/demo/session", json={"access_code": "wrong", "mode": "reviewer"})
        assert g_resp.status_code == 200
        g_info = g_resp.json()
        assert g_info["role"] == "guest_readonly"
        assert guest_client.post(
            "/api/sandbox/transactions",
            json={"amount_minor": 4500000, "transfer_type": "same_day", "clock_case": "early_morning_ist"},
            headers={CSRF_HEADER_NAME: g_info["csrf_token"]},
        ).status_code == 403

        # Disallowed Origin rejected 403
        assert guest_client.post(
            "/api/demo/session",
            json={"mode": "guest"},
            headers={"Origin": "https://evil.example.com"},
        ).status_code == 403

        # Tenant A reviewer session (cookie + CSRF required on mutations)
        client_a = TestClient(app)
        s_a_resp = client_a.post(
            "/api/demo/session",
            json={"access_code": "secret-reviewer-code", "mode": "reviewer", "reviewer_label": "revA"},
            headers={"Origin": "http://localhost:5173"},
        )
        assert s_a_resp.status_code == 200
        assert "httponly" in s_a_resp.headers.get("set-cookie", "").lower()
        assert "samesite=lax" in s_a_resp.headers.get("set-cookie", "").lower()
        s_a = s_a_resp.json()
        assert s_a["role"] == "reviewer"

        # Cookie mutation WITHOUT X-CSRF-Token fails 403
        no_csrf = client_a.post(
            "/api/sandbox/transactions",
            json={"amount_minor": 4500000, "transfer_type": "same_day", "clock_case": "early_morning_ist"},
        )
        assert no_csrf.status_code == 403

        # With CSRF token -> executes sandbox tx & opens incident
        tx_resp = client_a.post(
            "/api/sandbox/transactions",
            json={"amount_minor": 4500000, "transfer_type": "same_day", "clock_case": "early_morning_ist", "idempotency_key": "k-1"},
            headers={CSRF_HEADER_NAME: s_a["csrf_token"]},
        )
        assert tx_resp.status_code == 200
        inc_id = tx_resp.json()["incident_id"]
        assert inc_id

        # Append two events and test SSE Last-Event-ID replay
        store.append_event(s_a["tenant_id"], inc_id, "turn_started", 1, {"step": 1})
        store.append_event(s_a["tenant_id"], inc_id, "report_ready", 1, {"step": 2})
        sse_resp = client_a.get(
            f"/api/incidents/{inc_id}/events",
            headers={"Last-Event-ID": "1"},
        )
        assert sse_resp.status_code == 200
        assert "id: 2" in sse_resp.text
        assert "id: 1" not in sse_resp.text

        # Tenant B reviewer session CANNOT access Tenant A's incident, SSE, audit, or handover
        client_b = TestClient(app)
        s_b = client_b.post(
            "/api/demo/session",
            json={"access_code": "secret-reviewer-code", "mode": "reviewer", "reviewer_label": "revB"},
        ).json()
        assert s_b["tenant_id"] != s_a["tenant_id"]
        assert client_b.get(f"/api/incidents/{inc_id}").status_code == 404
        assert client_b.get(f"/api/incidents/{inc_id}/events").status_code == 404
        assert client_b.get(f"/api/incidents/{inc_id}/audit").status_code == 404
        assert client_b.get(f"/api/incidents/{inc_id}/handover").status_code == 404
        assert client_b.post(
            f"/api/incidents/{inc_id}/turns",
            json={"message": "steal", "client_request_id": "idor-1"},
            headers={CSRF_HEADER_NAME: s_b["csrf_token"]},
        ).status_code == 404
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 7. MCP initialize / tools/list / tools/call over ASGI
# ---------------------------------------------------------------------------

async def test_mcp_protocol_initialize_list_and_call_over_asgi(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "mcp.db")
    set_state_store(store)
    try:
        app = _build_test_app(store, sandbox=FakeSandboxClient())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # Unauthenticated MCP rejected 401
            unauth = await client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"})
            assert unauth.status_code == 401

            # Create reviewer session -> get signed Bearer token
            s_resp = await client.post("/api/demo/session", json={"mode": "reviewer"})
            assert s_resp.status_code == 200
            token = s_resp.headers[SESSION_TOKEN_HEADER]
            session_info = s_resp.json()
            _make_verified_incident(store, session_info["tenant_id"], session_info["actor_id"])

            headers = {
                "Authorization": f"Bearer {token}",
                "Accept": "application/json, text/event-stream",
            }
            init_resp = await client.post(
                "/mcp",
                headers=headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-03-26",
                        "capabilities": {},
                        "clientInfo": {"name": "test-client", "version": "1.0"},
                    },
                },
            )
            assert init_resp.status_code == 200
            mcp_sid = init_resp.headers["mcp-session-id"]
            mcp_headers = {**headers, "mcp-session-id": mcp_sid}

            notif_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            assert notif_resp.status_code == 202

            list_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            assert list_resp.status_code == 200
            tool_names = {t["name"] for t in list_resp.json()["result"]["tools"]}
            assert "list_incidents" in tool_names
            assert "search_runbooks" in tool_names
            assert "propose_action" in tool_names
            assert "execute_approved" not in tool_names
            assert "execute_operation" not in tool_names
            assert "create_github_issue" not in tool_names

            call_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "search_runbooks", "arguments": {"query": "Asia/Kolkata cutoff"}},
                },
            )
            assert call_resp.status_code == 200
            payload_text = call_resp.json()["result"]["content"][0]["text"]
            assert "DOC-CUTOFF-01" in payload_text

            # Path traversal blocked on inspect_git_commit
            trav_resp = await client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 4,
                    "method": "tools/call",
                    "params": {
                        "name": "inspect_git_commit",
                        "arguments": {"repo": "clientrepo", "path": "../../.env"},
                    },
                },
            )
            assert trav_resp.status_code == 200
            assert trav_resp.json()["result"]["isError"] is True
    finally:
        set_state_store(None)
        store.close()


# ---------------------------------------------------------------------------
# 8. LangGraph workflow + contradictory evidence supersession + turn cancellation
# ---------------------------------------------------------------------------

async def test_langgraph_contradictory_evidence_supersession_and_turn_cancellation(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "langgraph.db")
    try:
        session, _ = create_demo_session(DemoSessionCreateRequest(), store)
        now = "2026-10-07T19:00:00Z"
        inc = store.create_incident(
            IncidentRecord(
                incident_id="INC-LG-1",
                tenant_id=session.tenant_id,
                actor_id=session.actor_id,
                trace_id="tr-lg-1",
                bad_sha="badsha111",
                status=IncidentStatus.DETECTED,
                revision=1,
                severity=Severity.P2,
                owner_team="team-payments",
                title="Transfer failure S01",
                description="Same-day transfer rejected after 4 PM IST on TXN-1009",
                signature="sig-lg-1",
                detected_at=now,
                updated_at=now,
            )
        )
        svc = ActionService(store=store, sandbox_client=FakeSandboxClient())
        wf = CauseCallWorkflow(store=store, action_service=svc, sandbox_client=FakeSandboxClient())

        # Turn 1: investigates S01 and creates pending Proposal P1
        turn1 = await wf.run_turn(
            session=session,
            incident_id=inc.incident_id,
            req=TurnRequest(
                message="Investigate S01 same-day transfer rejection at 4:02 PM IST",
                selected_artifact_id="S01",
                client_request_id="lg-t1",
            ),
            auto_propose=True,
        )
        assert turn1.status == IncidentStatus.AWAITING_APPROVAL
        assert turn1.proposal_id is not None
        p1 = store.get_proposal(session.tenant_id, turn1.proposal_id)
        assert p1 is not None and p1.status == "pending"

        # Turn 2: contradictory evidence referencing S06 daily limit -> reopens & supersedes P1
        turn2 = await wf.run_turn(
            session=session,
            incident_id=inc.incident_id,
            req=TurnRequest(
                message="Contradictory new evidence: failure was TXN-6001 in app/limits/daily_limit.py, not cutoff.py",
                selected_artifact_id="S06",
                client_request_id="lg-t2",
            ),
            auto_propose=False,
            human_context_source="EVIDENCE_UPDATE",
        )
        assert turn2.status == IncidentStatus.ROOT_CAUSE_VERIFIED
        assert store.get_proposal(session.tenant_id, p1.proposal_id).status == "superseded"

        # Old proposal approval MUST be blocked after supersession
        with pytest.raises(StoreConflictError):
            svc.decide(
                session=session,
                proposal_id=p1.proposal_id,
                decision=ProposalDecisionRequest(
                    decision="approve",
                    challenge_id=p1.challenge_id,
                    expected_incident_revision=p1.incident_revision,
                    expected_action_revision=p1.action_revision,
                    expected_hash=p1.canonical_hash,
                    client_request_id="stale-after-reopen",
                ),
            )

        events = store.list_events(session.tenant_id, inc.incident_id)
        event_types = [e.type.value for e in events]
        assert "incident_reopened" in event_types
        assert "proposal_invalidated" in event_types

        # Turn cancellation test: slow turn preempted by newer turn_revision
        coord = TurnCoordinator()
        slow_started = asyncio.Event()
        prior_culprits = list(store.get_incident(session.tenant_id, inc.incident_id).culprit_files)

        async def _slow_runner(inv_req: Any) -> ReportOutput:
            slow_started.set()
            await asyncio.sleep(0.15)
            # Even if runner finishes later with a report, turn cancellation must ignore it
            from engine.schemas import AgentRoutingPlan, DecisionBand, LeakCheckResult, TrustComponents, TrustSummary, Hypothesis, ExecutionMetadata
            return ReportOutput(
                investigation_id="INV-STALE-SLOW",
                ticket_id="TKT-SLOW",
                ticket_class=TicketClass.DATA_ISSUE,
                severity=Severity.P1,
                owner_team="team-core-ledger",
                summary="Stale slow result that should be discarded",
                routing_plan=AgentRoutingPlan(ticket_class=TicketClass.DATA_ISSUE, severity=Severity.P1, active_agents=["CodeAgent"]),
                probable_root_cause=Hypothesis(hypothesis_id="H1", statement="Wrong culprit", culprit_files=["app/fees/calculator.py"], score=0.9),
                trust=TrustSummary(score=0.9, band=DecisionBand.HIGH, policy_action=PolicyAction.CONCLUDE, components=TrustComponents(), rationale="ok"),
                customer_reply_draft="Clean reply.",
                leak_check=LeakCheckResult(passed=True),
                audit_ref="audit:slow",
                execution=ExecutionMetadata(),
            )

        slow_wf = CauseCallWorkflow(
            store=store,
            action_service=svc,
            coordinator=coord,
            investigation_runner=_slow_runner,
        )
        t_slow = asyncio.create_task(
            slow_wf.run_turn(
                session=session,
                incident_id=inc.incident_id,
                req=TurnRequest(message="Slow read", client_request_id="slow-1"),
                read_only=False,
            )
        )
        await slow_started.wait()
        coord.cancel_turn(session.tenant_id, inc.incident_id, 1)
        cancelled_resp = await t_slow
        assert cancelled_resp.abstention_reason == "turn_cancelled"
        assert store.get_incident(session.tenant_id, inc.incident_id).culprit_files == prior_culprits
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 9. Hardened A2A read-only enforcement
# ---------------------------------------------------------------------------

def test_a2a_is_strictly_read_only_and_scoped(tmp_path: Path) -> None:
    store = SQLiteStateStore(tmp_path / "a2a.db")
    try:
        app = _build_test_app(store)
        client = TestClient(app)

        card = client.get("/.well-known/agent.json").json()
        assert card["capabilities"]["readOnly"] is True
        assert card["capabilities"]["externalWriteBackAllowed"] is False

        # Reject mutating RPC method
        bad_rpc = client.post("/a2a", json={"jsonrpc": "2.0", "id": "x", "method": "tasks/approve", "params": {}})
        assert bad_rpc.status_code == 200
        assert bad_rpc.json()["error"]["code"] == -32003

        # Reject auto_approve flag
        bad_send = client.post(
            "/a2a/tasks/send",
            json={"id": "t-ro", "auto_approve": True, "text": "test"},
        )
        assert bad_send.status_code == 403
    finally:
        store.close()


# ---------------------------------------------------------------------------
# 10. Firestore @firestore.transactional unit test (mocked DB)
# ---------------------------------------------------------------------------

def test_firestore_transactional_cas_events_and_single_operation_reservation() -> None:
    fake_db = FakeFirestoreDB()
    fs_store = FirestoreStateStore(client=fake_db)
    assert fs_store.ready is True
    assert fs_store.backend_name == "firestore"

    session, _ = create_demo_session(DemoSessionCreateRequest(), fs_store)
    inc = _make_verified_incident(fs_store, session.tenant_id, session.actor_id)

    # CAS mismatch raises StoreConflictError
    with pytest.raises(StoreConflictError):
        fs_store.update_incident_cas(session.tenant_id, inc.incident_id, expected_revision=999, updates={"title": "bad"})

    # Monotonic event seq via @firestore.transactional
    e1 = fs_store.append_event(session.tenant_id, inc.incident_id, "turn_started", inc.revision, {"a": 1})
    e2 = fs_store.append_event(session.tenant_id, inc.incident_id, "report_ready", inc.revision, {"a": 2})
    assert (e1.seq, e2.seq) == (1, 2)

    svc = ActionService(store=fs_store, sandbox_client=FakeSandboxClient())
    prop = svc.propose(
        session=session,
        incident_id=inc.incident_id,
        req=ProposalCreateRequest(
            action_kind=ActionKind.STAGE_FIXED_ARTIFACT,
            severity=Severity.P1,
            assignee="oncall",
            title="Firestore CAS proposal",
            description="Verify @firestore.transactional",
            target_repo="org/sandbox",
            target_jira_project="CC",
            expected_incident_revision=inc.revision,
        ),
    )

    _, op1 = svc.decide(
        session=session,
        proposal_id=prop.proposal_id,
        decision=ProposalDecisionRequest(
            decision="approve",
            challenge_id=prop.challenge_id,
            expected_incident_revision=prop.incident_revision,
            expected_action_revision=prop.action_revision,
            expected_hash=prop.canonical_hash,
            client_request_id="fs-1",
        ),
    )
    assert op1 is not None

    # Replay approval on Firestore MUST fail 409
    with pytest.raises(StoreConflictError):
        svc.decide(
            session=session,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="fs-2",
            ),
        )


# ---------------------------------------------------------------------------
# 11. Partial effects preservation, quotas, knowledge scope, and handover
# ---------------------------------------------------------------------------

async def test_partial_effects_preserved_and_knowledge_tenant_isolated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = SQLiteStateStore(tmp_path / "partial.db")
    try:
        s1, _ = create_demo_session(DemoSessionCreateRequest(reviewer_label="t1"), store)
        s2, _ = create_demo_session(DemoSessionCreateRequest(reviewer_label="t2"), store)
        inc = _make_verified_incident(store, s1.tenant_id, s1.actor_id)

        gh, _, counters = _make_mock_providers()
        # Start with unconfigured Jira so composite partially succeeds on github_issue + github_pr + sandbox_stage?
        # Here Jira is unconfigured -> github_issue VERIFIED, jira_ticket FAILED, github_pr VERIFIED, sandbox_stage VERIFIED
        unconfigured_jira = JiraProvider(base_url="", project="", email="", api_token="")
        sbx = FakeSandboxClient()
        svc_partial = ActionService(
            store=store,
            sandbox_client=sbx,
            github_provider=gh,
            jira_provider=unconfigured_jira,
        )
        prop = svc_partial.propose(
            session=s1,
            incident_id=inc.incident_id,
            req=ProposalCreateRequest(
                action_kind=ActionKind.COMPOSITE_REMEDIATION,
                severity=Severity.P1,
                assignee="oncall",
                title="Partial composite",
                description="GitHub succeeds, Jira unconfigured",
                target_repo="org/sandbox",
                target_jira_project="CC",
                expected_incident_revision=inc.revision,
            ),
        )
        _, op = svc_partial.decide(
            session=s1,
            proposal_id=prop.proposal_id,
            decision=ProposalDecisionRequest(
                decision="approve",
                challenge_id=prop.challenge_id,
                expected_incident_revision=prop.incident_revision,
                expected_action_revision=prop.action_revision,
                expected_hash=prop.canonical_hash,
                client_request_id="part-1",
            ),
        )
        assert op is not None
        op_partial = await svc_partial.execute_operation(s1.tenant_id, op.operation_id)
        assert op_partial.status == OperationStatus.PARTIAL
        assert op_partial.effects["github_issue"] == EffectStatus.VERIFIED
        assert op_partial.effects["jira_ticket"] == EffectStatus.FAILED
        assert op_partial.effects["github_pr"] == EffectStatus.VERIFIED
        assert counters["gh_issue_post"] == 1
        assert counters["gh_pr_post"] == 1

        # Closure blocked on partial external effects
        with pytest.raises(ActionGateError, match="unverified effects"):
            await svc_partial.verify_and_close_incident(
                session=s1,
                incident_id=inc.incident_id,
                req=VerifyCloseRequest(operation_id=op.operation_id),
            )

        # Retry with working Jira -> MUST NOT re-POST GitHub issue or PR!
        _, good_jira, counters2 = _make_mock_providers()
        svc_retry = ActionService(
            store=store,
            sandbox_client=sbx,
            github_provider=gh,
            jira_provider=good_jira,
        )
        op_completed = await svc_retry.execute_operation(s1.tenant_id, op.operation_id)
        assert op_completed.status == OperationStatus.COMPLETED
        assert counters["gh_issue_post"] == 1
        assert counters["gh_pr_post"] == 1
        assert counters2["jira_post"] == 1

        # Cross-tenant knowledge summary isolation
        index_verified_summary(
            store,
            tenant_id=s1.tenant_id,
            incident_id=inc.incident_id,
            source_revision="fixsha222",
            signature="cutoff-ist",
            summary_text="Verified cutoff fix for tenant 1",
            culprit_files=["app/transfers/cutoff.py"],
        )
        t1_mem = search_knowledge(store, tenant_id=s1.tenant_id, query="cutoff")
        t2_mem = search_knowledge(store, tenant_id=s2.tenant_id, query="cutoff")
        assert any(h["source_kind"] == "verified_summary" for h in t1_mem["hits"])
        assert not any(h["source_kind"] == "verified_summary" for h in t2_mem["hits"])
        assert len(search_runbooks("cutoff") ) >= 1

        # Turn quota exhaustion -> 429
        monkeypatch.setenv("DEMO_QUOTA_TURNS", "1")
        app = _build_test_app(store, sandbox=sbx)
        client = TestClient(app)
        s_quota = client.post("/api/demo/session", json={"mode": "reviewer"}).json()
        assert s_quota["quota_turns_remaining"] == 1
        inc_q = _make_verified_incident(store, s_quota["tenant_id"], s_quota["actor_id"])
        r1 = client.post(
            f"/api/incidents/{inc_q.incident_id}/turns",
            json={"message": "check cutoff", "client_request_id": "quota-1"},
            headers={CSRF_HEADER_NAME: s_quota["csrf_token"]},
        )
        assert r1.status_code == 200
        r2 = client.post(
            f"/api/incidents/{inc_q.incident_id}/turns",
            json={"message": "second turn", "client_request_id": "quota-2"},
            headers={CSRF_HEADER_NAME: s_quota["csrf_token"]},
        )
        assert r2.status_code == 429

        # Handover separates proposed vs confirmed
        handover = client.get(f"/api/incidents/{inc_q.incident_id}/handover").json()
        assert "proposed_actions" in handover and "committed_effects" in handover
    finally:
        store.close()


def test_chat_routes_through_shared_verified_controller() -> None:
    from api.chat import router as chat_router

    app = FastAPI()
    app.include_router(chat_router)
    client = TestClient(app)

    resp = client.post(
        "/api/chat/stream",
        json={"message": "S01 same-day transfer TXN-1009 failed after 4:00 PM IST in cutoff.py", "session_id": "g01-check"},
    )
    assert resp.status_code == 200
    events = {}
    for block in resp.text.split("\n\n"):
        lines = block.strip().split("\n")
        ev = next((l[6:].strip() for l in lines if l.startswith("event:")), None)
        data = next((l[5:].strip() for l in lines if l.startswith("data:")), None)
        if ev and data:
            events[ev] = json.loads(data)

    assert "verdict_ready" in events
    verdict = events["verdict_ready"]
    assert verdict["investigation_id"].startswith("INV-")
    assert verdict["policy_action"] in {"CONCLUDE", "CONCLUDE_WITH_CAVEAT", "ABSTAIN"}
    assert verdict["trust_score"] != 0.5
    assert verdict["verified_claims_count"] >= 1
    assert len(verdict["citations"]) >= 1
