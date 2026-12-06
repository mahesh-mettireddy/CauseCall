"""Standalone tests for isolated transfers-demo-app microservice."""

from __future__ import annotations

import ast
import json
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import pytest

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app import sandbox_store  # noqa: E402
from app.main import app  # noqa: E402
from artifacts.bad import calculator as bad_calc, idempotency as bad_idem, sms as bad_sms  # noqa: E402
from artifacts.fixed import calculator as fixed_calc, idempotency as fixed_idem, sms as fixed_sms  # noqa: E402


@pytest.fixture
def sandbox_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    db_path = tmp_path / "sandbox_ledger.db"
    logs_path = tmp_path / "sandbox_logs.jsonl"
    monkeypatch.setenv("SANDBOX_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("SANDBOX_LOGS_PATH", str(logs_path))
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    monkeypatch.delenv("SANDBOX_SHARED_SECRET", raising=False)
    return TestClient(app)


def test_no_imports_from_causecall_or_engine() -> None:
    """transfers-demo-app must stay independently deployable with zero causecall/engine imports."""
    for py_file in _SERVICE_ROOT.rglob("*.py"):
        if ".venv" in py_file.parts:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    root = alias.name.split(".")[0]
                    assert root not in ("causecall", "engine"), f"Forbidden import {alias.name} in {py_file}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in ("causecall", "engine"), f"Forbidden import {node.module} in {py_file}"


def test_health_and_revision_attestation(sandbox_client: TestClient) -> None:
    hz = sandbox_client.get("/healthz")
    assert hz.status_code == 200
    assert hz.json()["status"] == "ok"
    assert hz.json()["active_artifact_id"] == "bad"

    hl = sandbox_client.get("/health")
    assert hl.status_code == 200
    assert hl.json()["status"] == "healthy"
    assert hl.json()["sqlite_ready"] is True

    rev_bad = sandbox_client.get("/api/revision", params={"artifact_id": "bad"})
    rev_fixed = sandbox_client.get("/api/revision", params={"artifact_id": "fixed"})
    assert rev_bad.status_code == 200
    assert rev_fixed.status_code == 200
    bad_data = rev_bad.json()
    fixed_data = rev_fixed.json()
    assert len(bad_data["runtime_sha"]) == 40
    assert len(fixed_data["runtime_sha"]) == 40
    assert bad_data["runtime_sha"] != fixed_data["runtime_sha"]
    assert bad_data["timezone_support"] == "Asia/Kolkata"
    assert "app/transfers/cutoff.py" in bad_data["files"]
    assert "app/limits/daily_limit.py" in fixed_data["files"]


def test_cutoff_clock_cases_bad_vs_fixed(sandbox_client: TestClient) -> None:
    # 1. early_morning_ist: 19:00 UTC = 00:30 IST -> fails on bad, passes on fixed
    bad_early = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "early_morning_ist",
            "idempotency_key": "idem-early-bad-1",
            "sender_account": "918273645501",
            "beneficiary_account": "102938475610",
        },
    )
    assert bad_early.status_code == 400
    bad_body = bad_early.json()
    assert bad_body["ok"] is False
    assert bad_body["status"] == "REJECTED_CUTOFF"
    assert bad_body["error_code"] == "CutoffExceededException"
    assert bad_body["artifact_id"] == "bad"
    assert bad_body["evaluated_clock_utc"] == "2026-10-13T19:00:00Z"
    assert bad_body["evaluated_clock_ist"].startswith("2026-10-14T00:30:00+05:30")
    assert bad_body["culprit_file"] == "app/transfers/cutoff.py"
    assert isinstance(bad_body["culprit_line"], int)

    # 2. midday_ist: 05:00 UTC = 10:30 IST -> passes on bad
    bad_mid = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "midday_ist",
            "idempotency_key": "idem-mid-bad-1",
        },
    )
    assert bad_mid.status_code == 200
    assert bad_mid.json()["status"] == "COMPLETED"

    # 3. after_cutoff_ist: 10:35 UTC = 16:05 IST -> bypasses bad check
    bad_after = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "after_cutoff_ist",
            "idempotency_key": "idem-after-bad-1",
        },
    )
    assert bad_after.status_code == 200
    assert bad_after.json()["status"] == "COMPLETED"

    # Stage fixed artifact
    stage_resp = sandbox_client.post(
        "/api/artifacts/stage",
        json={"artifact_id": "fixed", "operation_id": "op-stage-01"},
    )
    assert stage_resp.status_code == 200
    assert stage_resp.json()["artifact_id"] == "fixed"

    # Identical early_morning_ist input + fresh idempotency key now PASSES on fixed
    fixed_early = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "early_morning_ist",
            "idempotency_key": "idem-early-fixed-1",
            "sender_account": "918273645501",
            "beneficiary_account": "102938475610",
        },
    )
    assert fixed_early.status_code == 200
    fixed_body = fixed_early.json()
    assert fixed_body["ok"] is True
    assert fixed_body["status"] == "COMPLETED"
    assert fixed_body["artifact_id"] == "fixed"
    assert fixed_body["fee_minor"] == 56250

    # midday_ist passes on fixed
    fixed_mid = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "midday_ist",
            "idempotency_key": "idem-mid-fixed-1",
        },
    )
    assert fixed_mid.status_code == 200

    # after_cutoff_ist (16:05 IST) is rejected on fixed
    fixed_after = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "after_cutoff_ist",
            "idempotency_key": "idem-after-fixed-1",
        },
    )
    assert fixed_after.status_code == 400
    assert fixed_after.json()["error_code"] == "CutoffExceededException"


def test_custom_clock_and_daily_limit_boundary(sandbox_client: TestClient) -> None:
    # Missing clock_override_utc for custom -> 400
    missing_clock = sandbox_client.post(
        "/api/sandbox/transactions",
        json={"amount_minor": 100000, "clock_case": "custom"},
    )
    assert missing_clock.status_code == 400

    # Custom UTC 20:00 (= 01:30 IST next day) + exact INR 1,00,000 boundary -> rejected by daily_limit on bad
    bad_limit = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 10000000,
            "transfer_type": "same_day",
            "clock_case": "custom",
            "clock_override_utc": "2026-10-13T20:00:00Z",
            "idempotency_key": "idem-limit-bad-1",
        },
    )
    assert bad_limit.status_code == 422
    assert bad_limit.json()["error_code"] == "DailyLimitExceededException"
    assert bad_limit.json()["culprit_file"] == "app/limits/daily_limit.py"

    # Stage fixed and retry identical input with fresh idempotency key -> COMPLETED
    assert sandbox_client.post(
        "/api/artifacts/stage",
        json={"artifact_id": "fixed", "operation_id": "op-limit-fix"},
    ).status_code == 200

    fixed_limit = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 10000000,
            "transfer_type": "same_day",
            "clock_case": "custom",
            "clock_override_utc": "2026-10-13T20:00:00Z",
            "idempotency_key": "idem-limit-fixed-1",
        },
    )
    assert fixed_limit.status_code == 200
    assert fixed_limit.json()["status"] == "COMPLETED"
    assert fixed_limit.json()["fee_minor"] == 125000


def test_sqlite_persistence_idempotency_and_log_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "persist.db"
    logs_path = tmp_path / "persist_logs.jsonl"
    monkeypatch.setenv("SANDBOX_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("SANDBOX_LOGS_PATH", str(logs_path))
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    monkeypatch.setenv("SANDBOX_SHARED_SECRET", "top-secret-key")

    client1 = TestClient(app)

    # Stage without secret fails 401
    unauth = client1.post(
        "/api/artifacts/stage",
        json={"artifact_id": "fixed", "operation_id": "op-unauth"},
    )
    assert unauth.status_code == 401

    # Stage with wrong secret fails 401
    wrong = client1.post(
        "/api/artifacts/stage",
        headers={"X-Sandbox-Secret": "wrong"},
        json={"artifact_id": "fixed", "operation_id": "op-wrong"},
    )
    assert wrong.status_code == 401

    # Mismatched explicit artifact_id rejected with 409 before staging
    mismatch = client1.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 100000,
            "clock_case": "midday_ist",
            "artifact_id": "fixed",
        },
    )
    assert mismatch.status_code == 409

    # Stage fixed with valid secret
    staged = client1.post(
        "/api/artifacts/stage",
        headers={"X-Sandbox-Secret": "top-secret-key"},
        json={"artifact_id": "fixed", "operation_id": "op-auth-1"},
    )
    assert staged.status_code == 200

    # Execute transaction with sensitive account number & idempotency key
    tx = client1.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 250000,
            "clock_case": "early_morning_ist",
            "idempotency_key": "idem-persist-1",
            "sender_account": "918273645501",
            "beneficiary_account": "102938475610",
        },
    )
    assert tx.status_code == 200
    tx_data = tx.json()

    # Simulate service restart with a brand new TestClient instance against same SQLite DB
    client2 = TestClient(app)
    assert client2.get("/healthz").json()["active_artifact_id"] == "fixed"

    fetched = client2.get(f"/api/sandbox/transactions/{tx_data['transfer_id']}")
    assert fetched.status_code == 200
    rec = fetched.json()
    assert rec["transfer_id"] == tx_data["transfer_id"]
    assert rec["masked_account"] == "[ACCT_REDACTED]"
    assert "918273645501" not in json.dumps(rec)
    assert "102938475610" not in json.dumps(rec)

    # Duplicate idempotency key after restart -> HTTP 409
    dup = client2.post(
        "/api/sandbox/transactions",
        json={
            "amount_minor": 250000,
            "clock_case": "early_morning_ist",
            "idempotency_key": "idem-persist-1",
        },
    )
    assert dup.status_code == 409
    assert dup.json()["error_code"] == "DuplicateRequestException"
    assert dup.json()["deduplicated"] is True

    # Logs must have trace entries and zero raw account numbers or secrets
    logs_resp = client2.get("/api/logs", params={"trace_id": tx_data["trace_id"]})
    assert logs_resp.status_code == 200
    logs_payload = logs_resp.json()
    assert logs_payload["count"] >= 2
    raw_logs_text = logs_path.read_text(encoding="utf-8")
    assert "918273645501" not in raw_logs_text
    assert "102938475610" not in raw_logs_text
    assert "top-secret-key" not in raw_logs_text


def test_artifact_modules_fee_idempotency_sms_and_legacy_endpoint(sandbox_client: TestClient) -> None:
    assert fixed_calc.calculate_transfer_fee(803.40, tier="standard") == 10.04
    assert fixed_calc.calculate_transfer_fee_minor(4500000, tier="standard") == 56250
    assert bad_calc.calculate_transfer_fee(10000.0, tier="standard") == 125.0

    # Lowercase header missed by bad, detected by fixed
    assert bad_idem.extract_idempotency_key({"idempotency-key": "abc-123"}) is None
    assert fixed_idem.extract_idempotency_key({"idempotency-key": "abc-123"}) == "abc-123"

    # SMS retry behavior: bad fails immediately on first 503, fixed retries up to 3
    attempts_bad = 0

    def flaky_once(_r: str, _m: str) -> bool:
        nonlocal attempts_bad
        attempts_bad += 1
        return attempts_bad >= 2

    with pytest.raises(bad_sms.SMSDeliveryException):
        bad_sms.send_sms_notification("9999999999", "hi", gateway_fn=flaky_once)
    assert attempts_bad == 1

    attempts_fixed = 0

    def flaky_twice(_r: str, _m: str) -> bool:
        nonlocal attempts_fixed
        attempts_fixed += 1
        return attempts_fixed >= 3

    sms_res = fixed_sms.send_sms_notification("9999999999", "hi", gateway_fn=flaky_twice)
    assert sms_res == {"delivered": True, "attempts": 3}

    # Legacy endpoint compatibility (/api/transfers + /api/transfers/{id})
    legacy_resp = sandbox_client.post(
        "/api/transfers",
        json={
            "sender_account": "123456789012",
            "beneficiary_account": "987654321098",
            "amount": 5000.0,
            "transfer_type": "NEFT",
            "idempotency_key": "legacy-key-1",
        },
    )
    assert legacy_resp.status_code == 200
    legacy_id = legacy_resp.json()["transfer_id"]
    legacy_get = sandbox_client.get(f"/api/transfers/{legacy_id}")
    assert legacy_get.status_code == 200
    assert legacy_get.json()["transfer_id"] == legacy_id

    # Tenant-scoped COMPLETED log query must return the COMPLETED log entry for that tenant
    scoped_tx = sandbox_client.post(
        "/api/sandbox/transactions",
        json={
            "tenant_id": "tenant-logs-check",
            "amount_minor": 4500000,
            "transfer_type": "same_day",
            "clock_case": "midday_ist",
            "idempotency_key": "idem-log-scope-1",
        },
    )
    assert scoped_tx.status_code == 200
    assert scoped_tx.json()["status"] == "COMPLETED"
    logs_r = sandbox_client.get("/api/logs", params={"tenant_id": "tenant-logs-check", "trace_id": scoped_tx.json()["trace_id"]})
    assert logs_r.status_code == 200
    assert any("COMPLETED" in entry.get("message", "") for entry in logs_r.json().get("logs", []))


def test_sandbox_fail_closed_without_firestore_in_live_mode_and_tenant_lookup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.sandbox_store import check_sandbox_backend_ready, get_sandbox_state_backend

    monkeypatch.setenv("SANDBOX_MODE", "live")
    monkeypatch.setenv("SANDBOX_STATE_BACKEND", "sqlite")
    with pytest.raises(RuntimeError, match="silent SQLite fallback is prohibited"):
        get_sandbox_state_backend()
    backend, ok, err = check_sandbox_backend_ready()
    assert ok is False
    assert err and "firestore" in err.lower()
    monkeypatch.setenv("SANDBOX_MODE", "local")
    assert backend == "sqlite"


def test_execute_and_regression_preserve_firestore_backend_when_db_path_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When SANDBOX_STATE_BACKEND=firestore and db_path=None, execution and regression read Firestore staged state."""
    from app import sandbox_store
    from app.models import SandboxRegressionRequest, SandboxTransferRequest

    collections: dict[str, dict[str, dict]] = {}

    class _FakeSnap:
        def __init__(self, data: dict | None) -> None:
            self._data = data
            self.exists = data is not None

        def to_dict(self) -> dict | None:
            return dict(self._data) if self._data is not None else None

    class _FakeDoc:
        def __init__(self, col: str, doc_id: str) -> None:
            self._col = col
            self._doc_id = doc_id

        def get(self, transaction=None) -> _FakeSnap:  # noqa: ARG002
            return _FakeSnap(collections.setdefault(self._col, {}).get(self._doc_id))

        def set(self, data: dict, merge: bool = False) -> None:
            col_map = collections.setdefault(self._col, {})
            if merge and self._doc_id in col_map:
                merged = dict(col_map[self._doc_id])
                merged.update(data)
                col_map[self._doc_id] = merged
            else:
                col_map[self._doc_id] = dict(data)

    class _FakeQuery:
        def __init__(self, col: str, limit_n: int | None = None) -> None:
            self._col = col
            self._limit = limit_n

        def order_by(self, *_args, **_kwargs) -> "_FakeQuery":
            return self

        def limit(self, n: int) -> "_FakeQuery":
            return _FakeQuery(self._col, n)

        def stream(self):
            docs = [_FakeSnap(v) for v in collections.setdefault(self._col, {}).values()]
            return docs[: self._limit] if self._limit else docs

    class _FakeCollection:
        def __init__(self, col: str) -> None:
            self._col = col

        def document(self, doc_id: str) -> _FakeDoc:
            return _FakeDoc(self._col, doc_id)

        def order_by(self, *args, **kwargs) -> _FakeQuery:
            return _FakeQuery(self._col).order_by(*args, **kwargs)

    class _FakeTxn:
        def set(self, doc_ref: _FakeDoc, data: dict) -> None:
            doc_ref.set(data)

    class _FakeDB:
        def collection(self, name: str) -> _FakeCollection:
            return _FakeCollection(name)

        def transaction(self) -> _FakeTxn:
            return _FakeTxn()

    monkeypatch.setenv("SANDBOX_MODE", "live")
    monkeypatch.setenv("SANDBOX_STATE_BACKEND", "firestore")
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    monkeypatch.setattr(sandbox_store, "_get_firestore_db", lambda: _FakeDB())

    class _DirectTxn:
        def __call__(self, fn):
            return fn

    import google.cloud.firestore as gc_fs  # type: ignore[import]
    monkeypatch.setattr(gc_fs, "transactional", _DirectTxn(), raising=False)

    tenant = "tenant-fs-reg-check"
    sandbox_store.stage_artifact_in_store("fixed", "op-fs-stage-1", tenant_id=tenant)

    baseline = SandboxTransferRequest(
        tenant_id=tenant,
        amount_minor=4500000,
        transfer_type="same_day",
        tier="standard",
        clock_case="early_morning_ist",
        idempotency_key="fs-base-1",
    )
    tx = sandbox_store.execute_sandbox_transaction(baseline, persist=True)
    assert tx.artifact_id == "fixed"
    assert tx.ok is True

    import subprocess
    from types import SimpleNamespace

    monkeypatch.setenv("SANDBOX_REGRESSION_SUBPROCESS", "0")
    monkeypatch.setattr(
        sandbox_store.subprocess,
        "run",
        lambda *args, **kwargs: SimpleNamespace(returncode=0, stdout="8 passed in 0.1s", stderr=""),
    )

    reg = sandbox_store.run_sandbox_regression(
        SandboxRegressionRequest(
            incident_id="INC-FS-1",
            operation_id="op-fs-stage-1",
            artifact_id="fixed",
            baseline_input=baseline,
            fresh_idempotency_key="fs-retest-1",
        )
    )
    assert reg.pytest_passed is True, reg.pytest_summary
    assert reg.after_outcome["artifact_id"] == "fixed"
    assert reg.after_outcome["ok"] is True
    assert reg.same_input_verified is True
    assert reg.passed is True


def test_partial_staged_modules_attenuation_and_runtime_sha(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db_path = tmp_path / "partial.db"
    logs_path = tmp_path / "partial_logs.jsonl"
    monkeypatch.setenv("SANDBOX_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("SANDBOX_LOGS_PATH", str(logs_path))
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    monkeypatch.setenv("SANDBOX_FIXED_SHA", "a" * 40)

    rev_bad = sandbox_store.get_revision_info("bad", tenant_id="t-partial", db_path=db_path)
    sandbox_store.stage_artifact_in_store(
        "fixed",
        "op-partial-1",
        staged_modules=["daily_limit.py"],
        tenant_id="t-partial",
        db_path=db_path,
    )
    rev_partial = sandbox_store.get_revision_info("fixed", tenant_id="t-partial", db_path=db_path)
    assert rev_partial["staged_modules"] == ["daily_limit.py"]
    assert rev_partial["runtime_sha"] != rev_bad["runtime_sha"]
    assert rev_partial["runtime_sha"] != ("a" * 40)
    assert rev_partial["artifact_digest"] != rev_bad["artifact_digest"]
    assert rev_partial["files"]["app/limits/daily_limit.py"]["effective_artifact"] == "fixed"
    assert rev_partial["files"]["app/transfers/cutoff.py"]["effective_artifact"] == "bad"

    # Full stage restores all modules to fixed
    sandbox_store.stage_artifact_in_store(
        "fixed",
        "op-full-1",
        staged_modules=[],
        tenant_id="t-partial",
        db_path=db_path,
    )
    rev_full = sandbox_store.get_revision_info("fixed", tenant_id="t-partial", db_path=db_path)
    assert rev_full["runtime_sha"] != rev_partial["runtime_sha"]
    assert rev_full["files"]["app/transfers/cutoff.py"]["effective_artifact"] == "fixed"
