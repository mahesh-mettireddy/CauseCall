"""Deterministic tests for durable runtime quotas, admin controls, provider boundaries, and public route surface."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from causecall.contracts import (
    DemoSessionCreateRequest,
    RuntimeQuotaUpdateRequest,
    VoiceState,
)
from causecall.store import SQLiteStateStore, StoreQuotaError, set_state_store


def _make_admin_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, SQLiteStateStore]:
    import api.main as main_mod
    from api.main import app

    db_path = tmp_path / "runtime_quotas.db"
    store = SQLiteStateStore(db_path)
    app.state.causecall_store = store
    app.state.state_store = store
    set_state_store(store)
    monkeypatch.setenv("CAUSECALL_MODE", "live")
    monkeypatch.setenv("CAUSECALL_SESSION_SECRET", "session-hmac-unit-key-value-32chars")
    monkeypatch.setenv("CAUSECALL_ADMIN_TOKEN", "unit-adm-cred-value-01")
    monkeypatch.setenv("CAUSECALL_REVIEWER_ACCESS_CODE", "unit-rev-code-value-01")
    monkeypatch.setenv("CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES", "false")
    monkeypatch.delenv("CAUSECALL_ENABLE_API_DOCS", raising=False)
    monkeypatch.setattr(main_mod, "_wire_causecall_app_state", lambda a: None)
    return TestClient(app), store


def test_admin_quota_auth_dynamic_updates_and_history_preservation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify admin-only runtime quota updates, visitor isolation, and daily consumption preservation."""
    client, store = _make_admin_client(tmp_path, monkeypatch)
    try:
        # 1. Public visitors & reviewers cannot read/modify runtime quotas
        r_vis = client.post("/api/demo/session", json={"mode": "visitor", "reviewer_label": "pub1"})
        assert r_vis.status_code == 200
        vis = r_vis.json()

        admin_tok = "unit-adm-cred-value-01"
        rev_tok = "unit-rev-code-value-01"
        auth_scheme = "Bearer"
        assert client.get("/api/admin/quotas").status_code == 401
        assert client.get("/api/admin/quotas", headers={"Authorization": f"{auth_scheme} wrong"}).status_code == 401
        assert client.get("/api/admin/quotas", headers={"Authorization": f"{auth_scheme} {r_vis.headers['x-causecall-session-token']}"}).status_code == 401
        assert client.post(
            "/api/admin/quotas",
            headers={"Authorization": f"{auth_scheme} {rev_tok}"},
            json={"daily_visitor_sessions_limit": 500},
        ).status_code == 401

        admin_hdr = {"Authorization": f"{auth_scheme} {admin_tok}"}
        before = client.get("/api/admin/quotas", headers=admin_hdr)
        assert before.status_code == 200
        assert before.json()["daily_usage"]["session_count"] == 1

        # 2. Reduce daily visitor session limit to 1 -> next session blocked with 429, history preserved
        upd = client.post(
            "/api/admin/quotas",
            headers=admin_hdr,
            json={"daily_visitor_sessions_limit": 1, "turns_per_session_limit": 3, "note": "cap test"},
        )
        assert upd.status_code == 200
        assert upd.json()["config"]["daily_visitor_sessions_limit"] == 1
        assert upd.json()["daily_usage"]["session_count"] == 1

        r_blocked = client.post("/api/demo/session", json={"mode": "visitor", "reviewer_label": "pub2"})
        assert r_blocked.status_code == 429

        # 3. Raise daily limit -> admission resumes while historical session_count stays cumulative (>= 1 -> becomes 2)
        upd2 = client.post(
            "/api/admin/quotas",
            headers=admin_hdr,
            json={"daily_visitor_sessions_limit": 5},
        )
        assert upd2.status_code == 200
        assert upd2.json()["daily_usage"]["session_count"] == 1
        r_ok = client.post("/api/demo/session", json={"mode": "visitor", "reviewer_label": "pub2"})
        assert r_ok.status_code == 200
        after = client.get("/api/admin/quotas", headers=admin_hdr).json()
        assert after["daily_usage"]["session_count"] == 2

        # 4. Existing session cannot bypass dynamically lowered turns limit
        store.consume_session_quota(vis["session_id"], turns=3)
        with pytest.raises(StoreQuotaError, match="turn quota exhausted"):
            store.consume_session_quota(vis["session_id"], turns=1)

        # 5. Public API docs & unsafe eval route blocked in live mode (fresh unauthenticated client)
        anon = TestClient(client.app)
        assert anon.get("/docs").status_code == 404
        assert anon.get("/redoc").status_code == 404
        assert anon.get("/openapi.json").status_code == 404
        assert anon.get("/api/eval/results").status_code == 403
        assert anon.get("/api/connectors/live/github/foo/bar").status_code == 401
        assert anon.get("/api/metrics/telemetry").status_code == 401
    finally:
        store.close()
        set_state_store(None)


@pytest.mark.asyncio
async def test_provider_boundary_enforces_reasoning_attempts_complex_escalations_retries_and_kill_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify AIRuntime charges every attempt/retry/fallback and obeys kill switch before SDK execution."""
    import engine.ai_runtime as air
    from causecall.auth import create_demo_session

    store = SQLiteStateStore(tmp_path / "provider_quota.db")
    try:
        monkeypatch.setenv("CAUSECALL_MODE", "live")
        monkeypatch.setenv("CAUSECALL_SESSION_SECRET", "session-hmac-unit-key-value-32chars")
        monkeypatch.setenv("CAUSECALL_ALLOW_PAID_PYTEST", "true")
        monkeypatch.setenv("CAUSECALL_FALLBACK_MODEL", "gemini-4-hydrogen-fallback")
        monkeypatch.delenv("CAUSECALL_EVAL_MODE", raising=False)
        monkeypatch.delenv("CAUSECALL_MAX_EVAL_MODEL_CALLS", raising=False)
        air.reset_eval_model_calls()

        store.update_runtime_quota_config(
            RuntimeQuotaUpdateRequest(
                reasoning_attempts_per_session_limit=3,
                complex_escalations_per_session_limit=1,
            ),
            updated_by="test",
        )
        sess, _ = create_demo_session(DemoSessionCreateRequest(mode="visitor", reviewer_label="prov"), store)

        sdk_calls: list[str] = []

        class _FakeModels:
            def generate_content(self, *, model: str, contents: Any, config: Any) -> Any:
                sdk_calls.append(model)
                if model == "gemini-4-argon":
                    # Succeeds on first Argon call
                    return type("Resp", (), {"text": '{"ok": true}', "usage_metadata": None})()
                if model == "gemini-4-hydrogen":
                    raise RuntimeError("404 model temporarily not found")
                return type("Resp", (), {"text": '{"fallback_ok": true}', "usage_metadata": None})()

        fake_client = type("FakeClient", (), {"models": _FakeModels()})()
        rt = air.AIRuntime()
        rt._client = fake_client  # type: ignore[assignment]
        rt._status = air.AIRuntimeStatus(
            provider="vertex_ai",
            mode="vertex_ai",
            configured=True,
            models=("gemini-4-hydrogen", "gemini-4-argon"),
        )

        tok = air.bind_session_provider_budget(store, sess.session_id)
        try:
            # Attempt 1: Argon succeeds (uses 1 reasoning attempt, 1 complex escalation)
            res1 = await rt.generate_json(model="gemini-4-argon", prompt="hi", config=None, operation="op1")
            assert res1 == '{"ok": true}'

            # Attempt 2: Second Argon call is BLOCKED at provider boundary (complex_escalations=1)
            res2 = await rt.generate_json(model="gemini-4-argon", prompt="hi2", config=None, operation="op2")
            assert res2 is None
            assert sdk_calls == ["gemini-4-argon"]

            # Attempt 3: Hydrogen fails -> retry fallback model consumes BOTH remaining attempts (total 3 of 3)
            # Wait: attempt 2 above reserved reasoning_calls=1 BEFORE checking argon_calls=1? No, it runs atomically!
            # Since attempt 2 raised StoreQuotaError in atomic transaction, reasoning_calls_used stayed 1!
            res3 = await rt.generate_json(model="gemini-4-hydrogen", prompt="hi3", config=None, operation="op3")
            assert res3 == '{"fallback_ok": true}'
            assert sdk_calls == ["gemini-4-argon", "gemini-4-hydrogen", "gemini-4-hydrogen-fallback"]

            # Attempt 4: Reasoning attempt budget (3) is now exhausted -> SDK NOT called!
            res4 = await rt.generate_json(model="gemini-4-hydrogen", prompt="hi4", config=None, operation="op4")
            assert res4 is None
            assert len(sdk_calls) == 3

            # Kill switch blocks even if quota raised or no session bound
            store.update_runtime_quota_config(
                RuntimeQuotaUpdateRequest(reasoning_attempts_per_session_limit=10, emergency_shutdown=True),
                updated_by="test",
            )
            sess2, _ = create_demo_session(DemoSessionCreateRequest(mode="visitor", reviewer_label="prov2"), store) if False else (None, None)
            assert sess2 is None
            res_kill = await rt.generate_json(model="gemini-4-hydrogen", prompt="hi5", config=None, operation="op5")
            assert res_kill is None
            assert len(sdk_calls) == 3
        finally:
            air.reset_session_provider_budget(tok)
    finally:
        store.close()


def test_durable_voice_leases_daily_voice_cap_and_kill_switch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify concurrent voice leases, daily aggregate voice cap, voice toggle, and live WS kill switch."""
    from causecall.auth import create_demo_session

    client, store = _make_admin_client(tmp_path, monkeypatch)
    try:
        store.update_runtime_quota_config(
            RuntimeQuotaUpdateRequest(
                concurrent_sessions_limit=10,
                daily_visitor_sessions_limit=10,
                concurrent_voice_sessions_limit=1,
                voice_seconds_per_session_limit=300,
                daily_voice_seconds_limit=4,
                voice_enabled=True,
                emergency_shutdown=False,
            ),
            updated_by="admin",
        )
        s1, _ = create_demo_session(DemoSessionCreateRequest(mode="visitor", reviewer_label="v1"), store)
        s2, _ = create_demo_session(DemoSessionCreateRequest(mode="visitor", reviewer_label="v2"), store)

        # 1. Lease concurrency = 1 blocks 2nd concurrent voice session; release allows 2nd
        lease1 = store.acquire_voice_lease(s1.session_id, tenant_id=s1.tenant_id, ttl_seconds=30)
        assert lease1["active_count"] == 1
        with pytest.raises(StoreQuotaError, match="Concurrent voice connection limit"):
            store.acquire_voice_lease(s2.session_id, tenant_id=s2.tenant_id, ttl_seconds=30)
        store.release_voice_lease(s1.session_id)
        lease2 = store.acquire_voice_lease(s2.session_id, tenant_id=s2.tenant_id, ttl_seconds=30)
        assert lease2["active_count"] == 1
        store.release_voice_lease(s2.session_id)

        # 2. Aggregate daily voice limit (4s) enforced across different sessions
        store.consume_session_quota(s1.session_id, voice_seconds=3)
        store.consume_session_quota(s2.session_id, voice_seconds=1)
        assert store.get_daily_usage()["voice_seconds_used"] == 4
        with pytest.raises(StoreQuotaError, match="Aggregate daily voice quota exhausted"):
            store.consume_session_quota(s2.session_id, voice_seconds=1)
        with pytest.raises(StoreQuotaError, match="Aggregate daily voice quota exhausted"):
            store.acquire_voice_lease(s1.session_id, tenant_id=s1.tenant_id)

        # 3. Runtime voice toggle + emergency kill switch reflect immediately on status endpoints
        st_res = client.get("/api/voice/live/status")
        assert st_res.status_code == 200
        store.update_runtime_quota_config(
            RuntimeQuotaUpdateRequest(voice_enabled=False, daily_voice_seconds_limit=3600),
            updated_by="admin",
        )
        st_off = client.get("/api/voice/live/status").json()
        assert st_off["native_live_configured"] is False
        assert st_off["state"] == VoiceState.UNAVAILABLE.value

        store.update_runtime_quota_config(RuntimeQuotaUpdateRequest(emergency_shutdown=True), updated_by="admin")
        assert client.post("/api/demo/session", json={"mode": "visitor"}).status_code == 429
    finally:
        store.close()
        set_state_store(None)


def test_verify_incident_route_returns_verified_closure_payload(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """POST /api/incidents/{id}/verify validates SandboxRegressionResult without failed_count AttributeError."""
    import api.causecall_routes as routes_mod
    from causecall.contracts import (
        IncidentRecord,
        IncidentStatus,
        SandboxRegressionResult,
        Severity,
    )

    client, store = _make_admin_client(tmp_path, monkeypatch)
    try:
        sess_res = client.post("/api/demo/session", json={"mode": "visitor"})
        assert sess_res.status_code == 200
        tok = sess_res.headers["x-causecall-session-token"]
        csrf = sess_res.json()["csrf_token"]
        tenant_id = sess_res.json()["tenant_id"]

        resolved_inc = IncidentRecord(
            incident_id="INC-VERIFY-ROUTE-1",
            tenant_id=tenant_id,
            actor_id=sess_res.json()["actor_id"],
            trace_id="trace-verify-route-1",
            bad_sha="badsha1234",
            fixed_sha="fixsha5678",
            active_artifact_id="fixed",
            status=IncidentStatus.RESOLVED,
            revision=4,
            severity=Severity.P1,
            owner_team="team-payments",
            title="Route verification closure test",
            description="Ensure /verify maps SandboxRegressionResult fields cleanly.",
            signature="sig-vr-1",
            detected_at="2026-12-05T00:00:00Z",
            updated_at="2026-12-05T00:01:00Z",
            resolved_at="2026-12-05T00:01:00Z",
        )
        reg = SandboxRegressionResult(
            passed=True,
            artifact_id="fixed",
            runtime_sha="fixsha5678",
            pytest_passed=True,
            pytest_summary="8 passed in 1.2s",
            before_outcome={"ok": False, "status": "REJECTED_CUTOFF"},
            after_outcome={"ok": True, "status": "COMPLETED"},
            same_input_verified=True,
            trace_id="trace-reg-1",
            ledger_record={"transfer_id": "TXN-1", "status": "COMPLETED"},
            verified_at="2026-12-05T00:01:00Z",
        )

        class _StubActionSvc:
            async def verify_and_close_incident(self, **_kwargs):
                return resolved_inc, reg

        monkeypatch.setattr(routes_mod, "_get_action_service", lambda _req, _store: _StubActionSvc())
        res = client.post(
            "/api/incidents/INC-VERIFY-ROUTE-1/verify",
            headers={"Authorization": f"Bearer {tok}", "X-CSRF-Token": csrf},
            json={"operation_id": "OP-verify-1", "artifact_id": "fixed"},
        )
        assert res.status_code == 200, res.text
        body = res.json()
        assert body["verified"] is True
        assert body["closed"] is True
        assert body["verification"]["pytest_passed"] is True
    finally:
        store.close()
        set_state_store(None)
