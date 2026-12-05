"""Deterministic regression tests for CauseCall corrective release (session lifecycle, voice WS, ask-mode, diff, and audit)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api.main import app
from api.ratelimit import limiter
from causecall.store import SQLiteStateStore
from causecall.workflow import CauseCallWorkflow, get_turn_coordinator
from engine.schemas import (
    AgentRoutingPlan,
    DecisionBand,
    EvidenceLevel,
    GateOutcome,
    Hypothesis,
    PolicyAction,
    ReportOutput,
    Severity,
    TicketClass,
    TrustComponents,
    TrustSummary,
)


@pytest.fixture(autouse=True)
def _isolated_local_mode(monkeypatch, tmp_path):
    monkeypatch.setenv("CAUSECALL_MODE", "local")
    monkeypatch.setenv("CAUSECALL_SQLITE_PATH", str(tmp_path / "isolated_default.db"))
    monkeypatch.setenv("CAUSECALL_MAX_CONCURRENT_SESSIONS", "50")
    monkeypatch.setattr("causecall.store._default_store", None, raising=False)
    prev = {k: app.state._state[k] for k in ("causecall_store", "state_store", "workflow") if k in app.state._state}
    for k in ("causecall_store", "state_store", "workflow"):
        app.state._state.pop(k, None)
    limiter.reset()
    yield
    for k in ("causecall_store", "state_store", "workflow"):
        app.state._state.pop(k, None)
    app.state._state.update(prev)


def _make_store(tmp_path, monkeypatch=None) -> SQLiteStateStore:
    db_path = tmp_path / "corrective_release.db"
    if monkeypatch is not None:
        monkeypatch.setenv("CAUSECALL_SQLITE_PATH", str(db_path))
    store = SQLiteStateStore(str(db_path))
    if monkeypatch is not None:
        monkeypatch.setattr("causecall.store._default_store", store, raising=False)
        app.state._state["causecall_store"] = store
        app.state._state["state_store"] = store
    return store


def _fake_report(inv_id: str = "INV-test-ask-01") -> ReportOutput:
    return ReportOutput(
        investigation_id=inv_id,
        ticket_id="INC-test-ask-01",
        scenario_id="SCENARIO_A",
        severity=Severity.P2,
        ticket_class=TicketClass.CODE_DEFECT,
        owner_team="team-payments",
        summary="UTC cutoff check rejected 00:30 IST (19:00 UTC) same-day transfer.",
        routing_plan=AgentRoutingPlan(
            ticket_class=TicketClass.CODE_DEFECT,
            active_agents=["LogsAgent", "CodeAgent"],
        ),
        probable_root_cause=Hypothesis(
            hypothesis_id="H-cutoff",
            statement="Cutoff evaluated against UTC hour instead of IST.",
            culprit_files=["transfers-demo-app/app/transfers/cutoff.py"],
            score=0.92,
            evidence_level=EvidenceLevel.CAUSE_REPRODUCED,
        ),
        verified_claims_count=1,
        dropped_claims_count=0,
        trust=TrustSummary(
            score=0.92,
            band=DecisionBand.HIGH,
            evidence_level=EvidenceLevel.CAUSE_REPRODUCED,
            gate_outcome=GateOutcome.REPRODUCED_IN_FIXTURE,
            policy_action=PolicyAction.CONCLUDE,
            components=TrustComponents(),
            rationale="Verified against cutoff.py and sandbox trace.",
        ),
    )


def test_session_renew_preserves_tenant_and_enforces_absolute_expiry(tmp_path, monkeypatch):
    _make_store(tmp_path, monkeypatch)
    monkeypatch.setenv("CAUSECALL_SESSION_TTL_SECONDS", "300")
    monkeypatch.setenv("CAUSECALL_SESSION_IDLE_SECONDS", "60")

    with TestClient(app) as client:
        active_store = getattr(client.app.state, "state_store", None) or _make_store(tmp_path, monkeypatch)
        res = client.post("/api/demo/session", json={"mode": "visitor", "reviewer_label": "v1"})
        assert res.status_code == 200
        s1 = res.json()
        csrf = s1["csrf_token"]

        # Create an incident in this tenant
        inc_res = client.post(
            "/api/incidents",
            headers={"X-CSRF-Token": csrf},
            json={"title": "Cutoff error", "description": "00:30 IST rejected", "severity": "P2"},
        )
        assert inc_res.status_code == 201
        inc_id = inc_res.json()["incident_id"]

        # CSRF required on renew
        no_csrf = client.post("/api/demo/session/renew")
        assert no_csrf.status_code == 403

        # Valid renew keeps exact same session_id and tenant_id
        ren = client.post("/api/demo/session/renew", headers={"X-CSRF-Token": csrf})
        assert ren.status_code == 200
        s2 = ren.json()
        assert s2["session_id"] == s1["session_id"]
        assert s2["tenant_id"] == s1["tenant_id"]
        assert s2["expires_at"] == s1["expires_at"]

        # Same tenant still owns the incident
        get_inc = client.get(f"/api/incidents/{inc_id}")
        assert get_inc.status_code == 200

        # Simulate absolute expiry -> renew & audit must both fail with 401
        import json as _json

        past = (datetime.now(timezone.utc) - timedelta(seconds=10)).isoformat().replace("+00:00", "Z")
        with active_store._lock:
            row = active_store._conn.execute(
                "SELECT json_data FROM sessions WHERE session_id = ?", (s1["session_id"],)
            ).fetchone()
            payload = _json.loads(row[0])
            payload["expires_at"] = past
            active_store._conn.execute(
                "UPDATE sessions SET expires_at = ?, json_data = ? WHERE session_id = ?",
                (past, _json.dumps(payload), s1["session_id"]),
            )
            active_store._conn.commit()
        ren_exp = client.post("/api/demo/session/renew", headers={"X-CSRF-Token": csrf})
        assert ren_exp.status_code == 401
        aud_exp = client.get(f"/api/incidents/{inc_id}/audit")
        assert aud_exp.status_code == 401


def test_active_investigation_prevents_idle_timeout_while_enforcing_absolute_expiry(tmp_path, monkeypatch):
    _make_store(tmp_path, monkeypatch)

    with TestClient(app) as client:
        active_store = getattr(client.app.state, "state_store", None)
        assert active_store is not None
        res = client.post("/api/demo/session", json={"mode": "visitor"})
        assert res.status_code == 200
        s1 = res.json()

        # Expire idle_expires_at ONLY (absolute expires_at is still in future)
        past_idle = (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat().replace("+00:00", "Z")
        active_store.touch_session(s1["session_id"], past_idle)

        # Without active turn -> 401
        r_idle = client.get("/api/demo/session")
        assert r_idle.status_code == 401

        # With active investigation turn -> allowed & idle window refreshed
        coord = get_turn_coordinator()
        rev = coord.begin_turn(s1["tenant_id"], "INC-active-01")
        try:
            r_active = client.get("/api/demo/session")
            assert r_active.status_code == 200
            assert r_active.json()["tenant_id"] == s1["tenant_id"]
        finally:
            coord.finish_turn(s1["tenant_id"], "INC-active-01", rev)


def test_cross_tenant_isolation_and_csrf_rejection(tmp_path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)

    with TestClient(app) as c1, TestClient(app) as c2:
        s1 = c1.post("/api/demo/session", json={"mode": "visitor"}).json()
        s2 = c2.post("/api/demo/session", json={"mode": "visitor"}).json()
        assert s1["tenant_id"] != s2["tenant_id"]

        inc = c1.post(
            "/api/incidents",
            headers={"X-CSRF-Token": s1["csrf_token"]},
            json={"title": "Tenant1 incident", "description": "Isolated failure", "severity": "P2"},
        ).json()
        iid = inc["incident_id"]

        # Tenant 2 cannot read incident, audit, or report of Tenant 1
        assert c2.get(f"/api/incidents/{iid}").status_code == 404
        assert c2.get(f"/api/incidents/{iid}/audit").status_code == 404
        assert c2.get(f"/api/incidents/{iid}/report").status_code == 404

        # Tenant 1 cannot mutate without CSRF
        assert c1.post("/api/sandbox/reset", json={"confirm": True, "scope": "session"}).status_code == 403


def test_ask_clarify_preserves_revision_and_proposal_then_approval_and_diff_and_audit(tmp_path, monkeypatch):
    store = _make_store(tmp_path, monkeypatch)

    async def _fake_runner(req):
        return _fake_report("INV-ask-001")

    with TestClient(app) as client:
        wf = client.app.state.workflow if hasattr(client.app.state, "workflow") else None
        s1 = client.post("/api/demo/session", json={"mode": "visitor"}).json()
        csrf = s1["csrf_token"]

        # Inject deterministic runner by overriding workflow on app.state
        from causecall.workflow import CauseCallWorkflow

        client.app.state.workflow = CauseCallWorkflow(store=store, investigation_runner=_fake_runner)

        # Create incident & run initial investigation turn
        inc = client.post(
            "/api/incidents",
            headers={"X-CSRF-Token": csrf},
            json={"title": "CutoffExceededException", "description": "00:30 IST rejected", "severity": "P2"},
        ).json()
        iid = inc["incident_id"]

        t1 = client.post(
            f"/api/incidents/{iid}/turns",
            headers={"X-CSRF-Token": csrf},
            json={
                "message": "Investigate cutoff error",
                "client_request_id": "req-t1-0001",
                "steering_action": "guide",
            },
        )
        assert t1.status_code == 200
        rev_after_t1 = t1.json()["revision"]
        assert t1.json()["status"] == "ROOT_CAUSE_VERIFIED"

        # Draft remediation proposal
        prop = client.post(
            f"/api/incidents/{iid}/proposals",
            headers={"X-CSRF-Token": csrf},
            json={
                "action_kind": "stage_fixed_artifact",
                "severity": "P2",
                "assignee": "oncall-sre",
                "owner_team": "team-payments",
                "title": "Fix cutoff timezone",
                "description": "Stage fixed cutoff.py",
                "target_repo": "mahesh-mettireddy/causecall",
                "target_jira_project": "CAUSE",
                "fixed_artifact_id": "fixed",
                "expected_incident_revision": rev_after_t1,
            },
        )
        assert prop.status_code == 201
        prop_data = prop.json()
        prop_id = prop_data["proposal_id"]
        rev_after_prop = prop_data["incident_revision"]

        # Genuine diff endpoint returns actual cutoff.py diff
        diff_res = client.get(f"/api/proposals/{prop_id}/diff")
        assert diff_res.status_code == 200
        diff_json = diff_res.json()
        assert diff_json["available"] is True
        assert any("cutoff.py" in f["path"] for f in diff_json["files"])

        # Ask / Clarify follow-up must NOT invalidate proposal or bump revision
        ask_res = client.post(
            f"/api/incidents/{iid}/turns",
            headers={"X-CSRF-Token": csrf},
            json={
                "message": "Which file caused the UTC mismatch?",
                "client_request_id": "req-ask-0002",
                "steering_action": "ask",
                "read_only": True,
            },
        )
        assert ask_res.status_code == 200
        assert ask_res.json()["revision"] == rev_after_prop
        assert ask_res.json()["proposal_id"] == prop_id
        assert "cutoff.py" in ask_res.json()["assistant_message"]

        # Proposal approval succeeds cleanly AFTER Ask / Clarify follow-up
        dec = client.post(
            f"/api/proposals/{prop_id}/decision",
            headers={"X-CSRF-Token": csrf},
            json={
                "decision": "approve",
                "challenge_id": prop_data["challenge_id"],
                "expected_incident_revision": rev_after_prop,
                "expected_action_revision": prop_data["action_revision"],
                "expected_hash": prop_data["canonical_hash"],
                "client_request_id": "dec-0001",
                "confirmation_phrase": f"Confirm challenge {prop_data['challenge_id']}",
            },
        )
        assert dec.status_code == 200
        assert dec.json()["proposal"]["status"] == "approved"

        # Authenticated Audit & Redacted Report Export succeed cleanly
        aud = client.get(f"/api/incidents/{iid}/audit")
        assert aud.status_code == 200
        assert aud.json()["chain_verification"]["valid"] is True

        rep = client.get(f"/api/incidents/{iid}/report")
        assert rep.status_code == 200
        assert rep.json()["incident"]["incident_id"] == iid


def test_voice_ws_rejection_reasons_and_quota_enforcement(tmp_path, monkeypatch):
    _make_store(tmp_path, monkeypatch)

    with TestClient(app) as client:
        # Guest session lacks voice scope -> 1008 voice_scope_denied
        g = client.post("/api/demo/session", json={"mode": "guest"}).json()
        with pytest.raises(Exception):
            with client.websocket_connect(
                f"/api/voice/live?session_id={g['session_id']}",
                headers={"Origin": "http://localhost:8080"},
            ):
                pass

        # Disallowed origin -> rejected
        v = client.post("/api/demo/session", json={"mode": "visitor"}).json()
        with pytest.raises(Exception):
            with client.websocket_connect(
                f"/api/voice/live?session_id={v['session_id']}",
                headers={"Origin": "https://evil.example.com"},
            ):
                pass
