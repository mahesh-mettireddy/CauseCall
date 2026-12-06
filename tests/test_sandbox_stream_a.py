"""Workstream A integration tests: isolated HTTP sandbox, SandboxClient, persistence, and live_adapter evidence."""

from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
import json
from pathlib import Path
import socket
import sys
import threading
import time
from typing import Iterator

import httpx
import pytest
import uvicorn

from causecall.contracts import (
    SandboxRegressionRequest,
    SandboxTransferRequest,
)
from causecall.integrations.sandbox_client import HttpSandboxClient, SandboxClientError
from causecall.ports import SandboxClient
from engine.adapters.live_adapter import (
    LiveGitCodeAdapter,
    LiveGitHistoryAdapter,
    LiveLogAdapter,
    LiveRecordAdapter,
)
from engine.schemas import EvidenceCard, SourceType, Stance, VerificationStatus
from engine.verifier import _verify_code, _verify_log, _verify_record

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEMO_APP_DIR = _REPO_ROOT / "transfers-demo-app"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _load_sandbox_asgi_app():
    demo_path = str(_DEMO_APP_DIR.resolve())
    if demo_path not in sys.path:
        sys.path.insert(0, demo_path)
    from app.main import app as sandbox_app

    return sandbox_app


@contextmanager
def _run_http_sandbox_server() -> Iterator[str]:
    sandbox_app = _load_sandbox_asgi_app()
    port = _free_port()
    config = uvicorn.Config(sandbox_app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    server.install_signal_handlers = lambda: None  # type: ignore[method-assign]

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 8.0
    ready = False
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{url}/healthz", timeout=0.5)
            if resp.status_code == 200:
                ready = True
                break
        except Exception:
            time.sleep(0.05)

    if not ready:
        server.should_exit = True
        thread.join(timeout=2)
        raise RuntimeError(f"Failed to start sandbox HTTP server at {url}")

    try:
        yield url
    finally:
        server.should_exit = True
        thread.join(timeout=5)


@pytest.fixture
def isolated_sandbox_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Path]:
    db_path = tmp_path / "sandbox_ledger.db"
    logs_path = tmp_path / "sandbox_logs.jsonl"
    monkeypatch.setenv("SANDBOX_SQLITE_PATH", str(db_path))
    monkeypatch.setenv("SANDBOX_LOGS_PATH", str(logs_path))
    monkeypatch.setenv("SANDBOX_DEFAULT_ARTIFACT", "bad")
    monkeypatch.setenv("SANDBOX_SHARED_SECRET", "stream-a-secret")
    monkeypatch.delenv("SANDBOX_URL", raising=False)
    monkeypatch.delenv("SANDBOX_AUDIENCE", raising=False)
    return {"db_path": db_path, "logs_path": logs_path}


@pytest.mark.asyncio
async def test_http_sandbox_bad_vs_fixed_cutoff_and_limit_identical_input(
    isolated_sandbox_env: dict[str, Path],
) -> None:
    with _run_http_sandbox_server() as base_url:
        client = HttpSandboxClient(base_url=base_url, shared_secret="stream-a-secret")
        assert isinstance(client, SandboxClient)

        health = await client.health()
        assert health["status"] == "healthy"
        assert health["active_artifact_id"] == "bad"

        rev_bad = await client.get_revision("bad")
        rev_fixed = await client.get_revision("fixed")
        bad_sha = rev_bad["runtime_sha"]
        fixed_sha = rev_fixed["runtime_sha"]
        assert len(bad_sha) == 40
        assert len(fixed_sha) == 40
        assert bad_sha != fixed_sha

        # Identical cutoff input: early_morning_ist (19:00 UTC = 00:30 IST)
        cutoff_base = SandboxTransferRequest(
            amount_minor=4500000,
            transfer_type="same_day",
            tier="standard",
            clock_case="early_morning_ist",
            idempotency_key="stream-a-cutoff-bad-1",
            sender_account="918273645501",
            beneficiary_account="102938475610",
        )
        bad_res = await client.execute_transaction(cutoff_base)
        assert bad_res.ok is False
        assert bad_res.http_status == 400
        assert bad_res.status == "REJECTED_CUTOFF"
        assert bad_res.error_code == "CutoffExceededException"
        assert bad_res.artifact_id == "bad"
        assert bad_res.runtime_sha == bad_sha
        assert bad_res.evaluated_clock_utc == "2026-10-13T19:00:00Z"
        assert bad_res.evaluated_clock_ist.startswith("2026-10-14T00:30:00+05:30")
        assert bad_res.culprit_file == "app/transfers/cutoff.py"
        assert isinstance(bad_res.culprit_line, int) and bad_res.culprit_line > 0
        assert len(bad_res.log_ids) >= 2

        # after_cutoff_ist (16:05 IST / 10:35 UTC) bypasses bad check
        bypass_res = await client.execute_transaction(
            SandboxTransferRequest(
                amount_minor=4500000,
                transfer_type="same_day",
                clock_case="after_cutoff_ist",
                idempotency_key="stream-a-after-bad-1",
            )
        )
        assert bypass_res.ok is True
        assert bypass_res.status == "COMPLETED"

        # Daily limit exact boundary (INR 1,00,000.00 = 10,000,000 minor) fails on bad
        limit_bad = await client.execute_transaction(
            SandboxTransferRequest(
                amount_minor=10000000,
                transfer_type="same_day",
                clock_case="midday_ist",
                idempotency_key="stream-a-limit-bad-1",
            )
        )
        assert limit_bad.ok is False
        assert limit_bad.http_status == 422
        assert limit_bad.status == "REJECTED_LIMIT"
        assert limit_bad.error_code == "DailyLimitExceededException"
        assert limit_bad.culprit_file == "app/limits/daily_limit.py"

        # Staging requires valid X-Sandbox-Secret; requesting unstaged artifact returns 409
        unauth_client = HttpSandboxClient(base_url=base_url, shared_secret="")
        with pytest.raises(SandboxClientError) as exc_unauth:
            await unauth_client.stage_artifact("fixed", "op-unauth")
        assert exc_unauth.value.status_code == 401

        with pytest.raises(SandboxClientError) as exc_unstaged:
            await client.execute_transaction(
                cutoff_base.model_copy(update={"idempotency_key": "unstaged-1", "artifact_id": "fixed"})
            )
        assert exc_unstaged.value.status_code == 409

        # Stage fixed artifact
        stage_res = await client.stage_artifact("fixed", "op-stage-fixed-1")
        assert stage_res["ok"] is True
        assert stage_res["artifact_id"] == "fixed"
        assert stage_res["runtime_sha"] == fixed_sha

        # Identical cutoff input + fresh idempotency key now PASSES on fixed
        fixed_res = await client.execute_transaction(
            cutoff_base.model_copy(update={"idempotency_key": "stream-a-cutoff-fixed-1"})
        )
        assert fixed_res.ok is True
        assert fixed_res.http_status == 200
        assert fixed_res.status == "COMPLETED"
        assert fixed_res.artifact_id == "fixed"
        assert fixed_res.runtime_sha == fixed_sha
        assert fixed_res.fee_minor == 56250

        # after_cutoff_ist (16:05 IST) is properly rejected on fixed
        fixed_after = await client.execute_transaction(
            SandboxTransferRequest(
                amount_minor=4500000,
                transfer_type="same_day",
                clock_case="after_cutoff_ist",
                idempotency_key="stream-a-after-fixed-1",
            )
        )
        assert fixed_after.ok is False
        assert fixed_after.http_status == 400
        assert fixed_after.error_code == "CutoffExceededException"

        # Identical daily limit boundary + fresh idempotency key PASSES on fixed
        limit_fixed = await client.execute_transaction(
            SandboxTransferRequest(
                amount_minor=10000000,
                transfer_type="same_day",
                clock_case="midday_ist",
                idempotency_key="stream-a-limit-fixed-1",
            )
        )
        assert limit_fixed.ok is True
        assert limit_fixed.status == "COMPLETED"
        assert limit_fixed.fee_minor == 125000
        assert limit_fixed.runtime_sha == fixed_sha


@pytest.mark.asyncio
async def test_sqlite_survival_across_http_server_restart(
    isolated_sandbox_env: dict[str, Path],
) -> None:
    with _run_http_sandbox_server() as url1:
        c1 = HttpSandboxClient(base_url=url1, shared_secret="stream-a-secret")
        await c1.stage_artifact("fixed", "op-restart-stage")
        tx = await c1.execute_transaction(
            SandboxTransferRequest(
                amount_minor=4500000,
                transfer_type="same_day",
                clock_case="early_morning_ist",
                idempotency_key="persist-key-across-restart",
                sender_account="918273645501",
                beneficiary_account="102938475610",
            )
        )
        assert tx.ok is True
        saved_transfer_id = tx.transfer_id
        saved_trace_id = tx.trace_id
        saved_sha = tx.runtime_sha

    # Start a brand new server instance pointing at the same SQLite DB & JSONL logs
    with _run_http_sandbox_server() as url2:
        c2 = HttpSandboxClient(base_url=url2, shared_secret="stream-a-secret")
        h2 = await c2.health()
        assert h2["active_artifact_id"] == "fixed"
        assert h2["runtime_sha"] == saved_sha

        rec = await c2.get_transaction(saved_transfer_id)
        assert rec is not None
        assert rec["transfer_id"] == saved_transfer_id
        assert rec["status"] == "COMPLETED"
        assert rec["masked_account"] == "[ACCT_REDACTED]"
        assert "918273645501" not in json.dumps(rec)

        dup = await c2.execute_transaction(
            SandboxTransferRequest(
                amount_minor=4500000,
                transfer_type="same_day",
                clock_case="early_morning_ist",
                idempotency_key="persist-key-across-restart",
            )
        )
        assert dup.ok is False
        assert dup.http_status == 409
        assert dup.error_code == "DuplicateRequestException"
        assert dup.deduplicated is True

        logs = await c2.query_logs(trace_id=saved_trace_id)
        assert len(logs) >= 2
        assert all("918273645501" not in json.dumps(item) for item in logs)


@pytest.mark.asyncio
async def test_http_regression_run_and_runtime_sha_tracking(
    isolated_sandbox_env: dict[str, Path],
) -> None:
    with _run_http_sandbox_server() as base_url:
        client = HttpSandboxClient(base_url=base_url, shared_secret="stream-a-secret")
        rev_bad = await client.get_revision("bad")
        rev_fixed = await client.get_revision("fixed")

        req = SandboxRegressionRequest(
            incident_id="INC-STREAM-A-01",
            operation_id="OP-STREAM-A-01",
            artifact_id="fixed",
            baseline_input=SandboxTransferRequest(
                amount_minor=4500000,
                transfer_type="same_day",
                clock_case="early_morning_ist",
            ),
            fresh_idempotency_key="reg-stream-a-fresh-01",
        )
        # Active-state regression check: while staged artifact is still 'bad', regression MUST fail!
        reg_unstaged = await client.run_regression(req)
        assert reg_unstaged.passed is False
        assert reg_unstaged.artifact_id == "bad"
        assert reg_unstaged.after_outcome["ok"] is False

        # Stage 'fixed' explicitly and confirm identical-input regression now passes on active state
        stage_res = await client.stage_artifact("fixed", "OP-STREAM-A-01")
        assert stage_res["artifact_id"] == "fixed"

        reg = await client.run_regression(
            SandboxRegressionRequest(
                incident_id="INC-STREAM-A-01",
                operation_id="OP-STREAM-A-01",
                artifact_id="fixed",
                baseline_input=req.baseline_input,
                fresh_idempotency_key="reg-stream-a-fresh-02",
            )
        )
        assert reg.passed is True
        assert reg.pytest_passed is True
        assert reg.same_input_verified is True
        assert reg.artifact_id == "fixed"
        assert reg.runtime_sha == rev_fixed["runtime_sha"]
        assert reg.before_outcome["ok"] is False
        assert reg.before_outcome["artifact_id"] == "bad"
        assert reg.before_outcome["runtime_sha"] == rev_bad["runtime_sha"]
        assert reg.after_outcome["ok"] is True
        assert reg.after_outcome["artifact_id"] == "fixed"
        assert reg.after_outcome["runtime_sha"] == rev_fixed["runtime_sha"]

        rec = await client.get_transaction(reg.ledger_record["transfer_id"])
        assert rec is not None
        assert rec["trace_id"] == reg.trace_id
        logs = await client.query_logs(trace_id=reg.trace_id)
        assert len(logs) >= 2


@pytest.mark.asyncio
async def test_sandbox_client_audience_asgi_gate_and_unreachable(
    isolated_sandbox_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. asgi://local blocked when mode is production/unset
    monkeypatch.setenv("CAUSECALL_MODE", "production")
    monkeypatch.delenv("CAUSECALL_EXECUTION_MODE", raising=False)
    monkeypatch.delenv("SANDBOX_ALLOW_ASGI_LOCAL", raising=False)
    blocked_client = HttpSandboxClient(base_url="asgi://local")
    with pytest.raises(SandboxClientError, match="local/test mode"):
        await blocked_client.health()

    # 2. asgi://local permitted when explicit local mode is set
    monkeypatch.setenv("CAUSECALL_MODE", "local")
    local_client = HttpSandboxClient(base_url="asgi://local")
    local_health = await local_client.health()
    assert local_health["status"] == "healthy"

    # 3. GCP ID token audience + X-Sandbox-Secret injection
    captured_headers: dict[str, str] = {}

    def fake_handler(request: httpx.Request) -> httpx.Response:
        captured_headers.update(dict(request.headers))
        return httpx.Response(200, json={"status": "healthy", "active_artifact_id": "bad", "runtime_sha": "a" * 40})

    mock_client = HttpSandboxClient(
        base_url="https://causecall-sandbox.example.run.app",
        audience="https://causecall-sandbox.example.run.app",
        shared_secret="aud-secret",
        transport=httpx.MockTransport(fake_handler),
        id_token_provider=lambda aud: f"id-token-for-{aud}",
    )
    res = await mock_client.health()
    assert res["status"] == "healthy"
    assert captured_headers.get("authorization") == "Bearer id-token-for-https://causecall-sandbox.example.run.app"
    assert captured_headers.get("x-sandbox-secret") == "aud-secret"

    # 4. Unreachable endpoint fails cleanly without fabricating passing outcome
    dead_port = _free_port()
    dead_client = HttpSandboxClient(base_url=f"http://127.0.0.1:{dead_port}", timeout=0.5)
    with pytest.raises(SandboxClientError):
        await dead_client.health()
    with pytest.raises(SandboxClientError):
        await dead_client.execute_transaction(SandboxTransferRequest(amount_minor=100000))
    with pytest.raises(SandboxClientError):
        await dead_client.query_logs()
    with pytest.raises(SandboxClientError):
        await dead_client.get_transaction("TXN-SBX-NONE")
    with pytest.raises(SandboxClientError):
        await dead_client.get_revision("bad")


def test_live_adapters_fetch_http_sandbox_evidence_and_verify(
    isolated_sandbox_env: dict[str, Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    with _run_http_sandbox_server() as base_url:
        monkeypatch.setenv("SANDBOX_URL", base_url)
        client = HttpSandboxClient(base_url=base_url, shared_secret="stream-a-secret")
        tx = asyncio.run(
            client.execute_transaction(
                SandboxTransferRequest(
                    amount_minor=4500000,
                    transfer_type="same_day",
                    clock_case="early_morning_ist",
                    idempotency_key="adapter-verify-01",
                )
            )
        )
        assert tx.ok is False
        assert tx.culprit_file == "app/transfers/cutoff.py"
        assert tx.culprit_line is not None

        # LiveLogAdapter fetches HTTP sandbox logs and passes verifier
        log_adapter = LiveLogAdapter()
        trace_logs = log_adapter.trace_lookup("LIVE", tx.trace_id)
        assert len(trace_logs) >= 2
        err_log = next(l for l in trace_logs if l.get("level") == "ERROR")
        log_card = EvidenceCard(
            card_id="LOG-001",
            specialist="LogsAgent",
            source_type=SourceType.LOG,
            pointer={"log_id": err_log["log_id"], "ts": err_log["ts"], "service": err_log["service"]},
            snippet=err_log["message"][:120],
            claim="Sandbox cutoff rejection observed",
            stance=Stance.SUPPORTS,
            observed_at=err_log["ts"],
        )
        assert _verify_log(log_card, log_adapter, "LIVE").status == VerificationStatus.VERIFIED

        # LiveRecordAdapter fetches HTTP sandbox record and passes verifier
        rec_adapter = LiveRecordAdapter()
        rec = rec_adapter.get_transfer_record("LIVE", tx.transfer_id)
        assert rec is not None
        assert rec["runtime_sha"] == tx.runtime_sha
        rec_card = EvidenceCard(
            card_id="REC-001",
            specialist="RecordAgent",
            source_type=SourceType.RECORD,
            pointer={"table": "transfers", "id": tx.transfer_id, "field": "status"},
            snippet=f"Transfer {tx.transfer_id}: status={rec['status']}",
            claim="Sandbox transfer record matches rejection",
            stance=Stance.SUPPORTS,
            observed_at=rec["created_at"],
        )
        assert _verify_record(rec_card, rec_adapter, "LIVE").status == VerificationStatus.VERIFIED

        # LiveGitCodeAdapter fetches active sandbox revision source & SHA and passes verifier
        code_adapter = LiveGitCodeAdapter()
        code_hits = code_adapter.search_code("cutoff.py", limit=5)
        sbx_hit = next(h for h in code_hits if h.get("sha") == tx.runtime_sha)
        line_no = int(sbx_hit["line_number"])
        code_card = EvidenceCard(
            card_id="CODE-001",
            specialist="CodeAgent",
            source_type=SourceType.CODE,
            pointer={
                "repo": "sandbox",
                "path": "app/transfers/cutoff.py",
                "line_start": line_no,
                "line_end": line_no,
                "sha": tx.runtime_sha,
            },
            snippet=sbx_hit["snippet"],
            claim="Active sandbox cutoff logic",
            stance=Stance.SUPPORTS,
            observed_at=datetime.now(timezone.utc).isoformat(),
        )
        assert _verify_code(code_card, code_adapter).status == VerificationStatus.VERIFIED

        git_logs = code_adapter.git_log("app/transfers/cutoff.py", n=5)
        assert any(item.get("sha") == tx.runtime_sha for item in git_logs)

        # LiveGitHistoryAdapter surfaces active sandbox revision deployment
        hist_adapter = LiveGitHistoryAdapter()
        changes = hist_adapter.recent_changes("2026-01-01T00:00:00Z", "2027-01-01T00:00:00Z")
        assert any(c.get("commit_sha") == tx.runtime_sha for c in changes)
