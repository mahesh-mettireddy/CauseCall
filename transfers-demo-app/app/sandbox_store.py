"""Persistent synthetic SQLite ledger, JSONL logger, clock, and artifact manager."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import threading
import traceback
from typing import Any, Optional
import uuid
from zoneinfo import ZoneInfo

_SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(_SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(_SERVICE_ROOT))

from app.config import (  # noqa: E402
    get_default_artifact,
    get_logs_path,
    get_sqlite_path,
    settings,
)
from app.models import (  # noqa: E402
    SandboxRegressionRequest,
    SandboxRegressionResult,
    SandboxTransactionResult,
    SandboxTransferRequest,
)
from artifacts.bad import (  # noqa: E402
    calculator as bad_calculator,
    cutoff as bad_cutoff,
    daily_limit as bad_daily_limit,
    idempotency as bad_idempotency,
    sms as bad_sms,
)
from artifacts.fixed import (  # noqa: E402
    calculator as fixed_calculator,
    cutoff as fixed_cutoff,
    daily_limit as fixed_daily_limit,
    idempotency as fixed_idempotency,
    sms as fixed_sms,
)

_IST_ZONE = ZoneInfo("Asia/Kolkata")

_CLOCK_CASES: dict[str, datetime] = {
    "early_morning_ist": datetime(2026, 10, 13, 19, 0, 0, tzinfo=timezone.utc),
    "midday_ist": datetime(2026, 10, 13, 5, 0, 0, tzinfo=timezone.utc),
    "after_cutoff_ist": datetime(2026, 10, 13, 10, 35, 0, tzinfo=timezone.utc),
}

_LOGICAL_FILE_MAP: dict[str, str] = {
    "cutoff.py": "app/transfers/cutoff.py",
    "daily_limit.py": "app/limits/daily_limit.py",
    "calculator.py": "app/fees/calculator.py",
    "idempotency.py": "app/transfers/idempotency.py",
    "sms.py": "app/notifications/sms.py",
}

_POLICY_SUMMARIES: dict[str, dict[str, str]] = {
    "bad": {
        "cutoff": "Evaluates UTC hour >= 16 instead of Asia/Kolkata (defective)",
        "daily_limit": "Uses >= 100000.00 boundary, blocking exact INR 1,00,000 transfers (defective)",
        "fees": "Uses binary float rounding",
        "idempotency": "Case-sensitive Idempotency-Key header extraction",
        "sms": "Single attempt without retry backoff",
    },
    "fixed": {
        "cutoff": "Evaluates 16:00 cutoff in Asia/Kolkata (IST) per DOC-CUTOFF-01",
        "daily_limit": "Uses > 100000.00 boundary, permitting exact INR 1,00,000 transfers per DOC-LIMITS-01",
        "fees": "Uses Decimal ROUND_HALF_UP per DOC-FEES-01",
        "idempotency": "Case-insensitive Idempotency-Key with locked duplicate guard per DOC-IDEMPOTENCY-01",
        "sms": "Retries up to 3 attempts per DOC-SMS-01",
    },
}


class ClockConfigError(ValueError):
    """Raised when a custom clock timestamp is missing or malformed."""


class ArtifactNotStagedError(RuntimeError):
    """Raised when a transaction requests an artifact that is not currently staged."""


@dataclass(frozen=True)
class ArtifactBundle:
    artifact_id: str
    directory: Path
    cutoff: Any
    daily_limit: Any
    calculator: Any
    idempotency: Any
    sms: Any


_ARTIFACTS: dict[str, ArtifactBundle] = {
    "bad": ArtifactBundle(
        artifact_id="bad",
        directory=_SERVICE_ROOT / "artifacts" / "bad",
        cutoff=bad_cutoff,
        daily_limit=bad_daily_limit,
        calculator=bad_calculator,
        idempotency=bad_idempotency,
        sms=bad_sms,
    ),
    "fixed": ArtifactBundle(
        artifact_id="fixed",
        directory=_SERVICE_ROOT / "artifacts" / "fixed",
        cutoff=fixed_cutoff,
        daily_limit=fixed_daily_limit,
        calculator=fixed_calculator,
        idempotency=fixed_idempotency,
        sms=fixed_sms,
    ),
}

_STORE_LOCK = threading.RLock()


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def redact_sensitive_text(
    text: str,
    *,
    extra_secrets: Optional[list[str]] = None,
) -> str:
    """Scrub account numbers, phone numbers, and configured secret tokens from log text."""
    out = str(text or "")
    for secret in extra_secrets or []:
        if secret and len(secret.strip()) >= 4:
            out = out.replace(secret.strip(), "[ACCT_REDACTED]")
    out = re.sub(r"\b\d{10,18}\b", "[ACCT_REDACTED]", out)
    out = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*", r"\1[TOKEN_REDACTED]", out)
    return out


def resolve_clock(clock_case: str, clock_override_utc: Optional[str] = None) -> tuple[datetime, str, str]:
    """Resolve deterministic clock into (utc_dt, utc_iso, ist_iso)."""
    if clock_case in _CLOCK_CASES:
        dt_utc = _CLOCK_CASES[clock_case]
    elif clock_case == "custom":
        if not clock_override_utc or not clock_override_utc.strip():
            raise ClockConfigError("clock_override_utc is required when clock_case='custom'")
        raw = clock_override_utc.strip()
        try:
            parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ClockConfigError(f"Invalid clock_override_utc ISO-8601 timestamp: {raw}") from exc
        if parsed.tzinfo is None:
            dt_utc = parsed.replace(tzinfo=timezone.utc)
        else:
            dt_utc = parsed.astimezone(timezone.utc)
    else:
        raise ClockConfigError(f"Unsupported clock_case: {clock_case}")

    dt_ist = dt_utc.astimezone(_IST_ZONE)
    return dt_utc, dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"), dt_ist.isoformat()


def _compute_effective_artifact_hashes(
    artifact_id: str,
    staged_modules: Optional[list[str]] = None,
) -> tuple[str, str, dict[str, dict[str, Any]]]:
    """Compute deterministic 40-char runtime_sha, 64-char digest, and effective source metadata."""
    bundle = _ARTIFACTS[artifact_id]
    bad_bundle = _ARTIFACTS["bad"]
    partial_stage = bool(
        artifact_id == "fixed" and staged_modules is not None and len(staged_modules) > 0
    )
    allowed_fixed = set(staged_modules or []) if partial_stage else set()

    hasher = hashlib.sha256()
    files_meta: dict[str, dict[str, Any]] = {}
    for py_file in sorted(bundle.directory.glob("*.py"), key=lambda p: p.name):
        if py_file.name == "__init__.py":
            continue
        effective_bundle = (
            bad_bundle if (partial_stage and py_file.name not in allowed_fixed) else bundle
        )
        source_file = effective_bundle.directory / py_file.name
        if not source_file.exists():
            effective_bundle = bundle
            source_file = py_file
        raw_text = source_file.read_text(encoding="utf-8")
        normalized = raw_text.replace("\r\n", "\n")
        file_sha = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        logical_path = _LOGICAL_FILE_MAP.get(
            py_file.name, f"artifacts/{effective_bundle.artifact_id}/{py_file.name}"
        )
        hasher.update(logical_path.encode("utf-8"))
        hasher.update(b"\n")
        hasher.update(normalized.encode("utf-8"))
        hasher.update(b"\n")
        files_meta[logical_path] = {
            "logical_path": logical_path,
            "artifact_path": f"artifacts/{effective_bundle.artifact_id}/{py_file.name}",
            "effective_artifact": effective_bundle.artifact_id,
            "sha256": file_sha,
            "lines": len(normalized.splitlines()),
            "content": normalized,
        }

    artifact_digest = hasher.hexdigest()
    all_modules_fixed = not partial_stage or allowed_fixed.issuperset(set(_LOGICAL_FILE_MAP.keys()))
    env_override_key = f"SANDBOX_{bundle.artifact_id.upper()}_SHA"
    env_sha = os.environ.get(env_override_key, "").strip()
    if all_modules_fixed and re.fullmatch(r"[0-9a-fA-F]{40}", env_sha):
        runtime_sha = env_sha.lower()
    else:
        runtime_sha = artifact_digest[:40]
    return runtime_sha, artifact_digest, files_meta


def _compute_artifact_hashes(bundle: ArtifactBundle) -> tuple[str, str, dict[str, dict[str, Any]]]:
    """Compute deterministic 40-char runtime_sha, 64-char digest, and source metadata."""
    return _compute_effective_artifact_hashes(bundle.artifact_id, None)


def _state_scope(tenant_id: Optional[str]) -> str:
    clean = (tenant_id or "").strip()
    return clean if clean else "default"


def get_sandbox_state_backend() -> str:
    """Return configured sandbox state backend ('sqlite' local default, 'firestore' hosted)."""
    backend = os.environ.get("SANDBOX_STATE_BACKEND", "sqlite").strip().lower() or "sqlite"
    sandbox_mode = os.environ.get("SANDBOX_MODE", os.environ.get("CAUSECALL_MODE", "local")).strip().lower()
    if sandbox_mode != "local" and backend != "firestore":
        raise RuntimeError(
            "SANDBOX_STATE_BACKEND=firestore is required outside local mode; silent SQLite fallback is prohibited"
        )
    return backend


def check_sandbox_backend_ready() -> tuple[str, bool, Optional[str]]:
    """Verify configured sandbox state backend without silent fallback."""
    try:
        backend = get_sandbox_state_backend()
        if backend == "firestore":
            db = _get_firestore_db()
            list(db.collection("sandbox_state").limit(1).stream())
            return backend, True, None
        conn = _connect_sqlite(get_sqlite_path())
        try:
            conn.execute("SELECT 1").fetchone()
        finally:
            conn.close()
        return backend, True, None
    except Exception as exc:
        return os.environ.get("SANDBOX_STATE_BACKEND", "sqlite").strip().lower() or "sqlite", False, str(exc)[:200]


_FIRESTORE_DB: Any = None


def _get_firestore_db() -> Any:
    global _FIRESTORE_DB
    if _FIRESTORE_DB is not None:
        return _FIRESTORE_DB
    proj = (os.environ.get("FIRESTORE_PROJECT") or os.environ.get("GOOGLE_CLOUD_PROJECT") or "").strip()
    if not proj:
        raise RuntimeError("FIRESTORE_PROJECT or GOOGLE_CLOUD_PROJECT must be set when SANDBOX_STATE_BACKEND=firestore")
    from google.cloud import firestore  # type: ignore[import]

    _FIRESTORE_DB = firestore.Client(project=proj)
    return _FIRESTORE_DB


def _expected_fee_minor(amount_minor: int, tier: str) -> int:
    from decimal import Decimal, ROUND_HALF_UP

    rate = Decimal("0.02") if str(tier).strip().lower() == "express" else Decimal("0.0125")
    return int((Decimal(amount_minor) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def get_revision_info(
    artifact_id: Optional[str] = None,
    *,
    tenant_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Return attested revision metadata and source files for the specified or active artifact."""
    active_id = get_active_artifact_id(db_path=db_path, tenant_id=tenant_id)
    target_id = (artifact_id or active_id).strip().lower()
    if target_id not in _ARTIFACTS:
        raise ValueError(f"Unknown artifact_id '{artifact_id}'; expected 'bad' or 'fixed'")
    staged_op_id = get_last_staged_operation_id(db_path=db_path, tenant_id=tenant_id)
    staged_mods = get_staged_modules(db_path=db_path, tenant_id=tenant_id)
    effective_staged = staged_mods if (target_id == "fixed" and active_id == "fixed") else None
    runtime_sha, artifact_digest, files_meta = _compute_effective_artifact_hashes(target_id, effective_staged)
    policy_summary = dict(_POLICY_SUMMARIES[target_id])
    if effective_staged:
        mod_policy_key = {
            "cutoff.py": "cutoff",
            "daily_limit.py": "daily_limit",
            "calculator.py": "fees",
            "idempotency.py": "idempotency",
            "sms.py": "sms",
        }
        staged_set = set(effective_staged)
        for mod_name, policy_k in mod_policy_key.items():
            if mod_name not in staged_set:
                policy_summary[policy_k] = _POLICY_SUMMARIES["bad"][policy_k]
    return {
        "artifact_id": target_id,
        "active_artifact_id": active_id,
        "staged_operation_id": staged_op_id,
        "staged_modules": staged_mods,
        "state_backend": get_sandbox_state_backend(),
        "tenant_scope": _state_scope(tenant_id),
        "runtime_sha": runtime_sha,
        "artifact_digest": artifact_digest,
        "service": settings.app_name,
        "version": settings.version,
        "timezone_support": "Asia/Kolkata",
        "files": files_meta,
        "policy_summary": policy_summary,
        "attested_at": _utc_now_iso(),
    }


def _connect_sqlite(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=10.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA busy_timeout=5000;")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS sandbox_state (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS transfers (
            transfer_id TEXT PRIMARY KEY,
            trace_id TEXT NOT NULL,
            tenant_id TEXT,
            idempotency_key TEXT,
            amount_minor INTEGER NOT NULL,
            fee_minor INTEGER NOT NULL,
            amount REAL NOT NULL,
            fee REAL NOT NULL,
            currency TEXT NOT NULL,
            transfer_type TEXT NOT NULL,
            tier TEXT NOT NULL,
            status TEXT NOT NULL,
            http_status INTEGER NOT NULL,
            ok INTEGER NOT NULL,
            artifact_id TEXT NOT NULL,
            runtime_sha TEXT NOT NULL,
            evaluated_clock_utc TEXT NOT NULL,
            evaluated_clock_ist TEXT NOT NULL,
            masked_account TEXT NOT NULL,
            error_code TEXT,
            error_message TEXT,
            culprit_file TEXT,
            culprit_line INTEGER,
            log_ids_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS idempotency_keys (
            idempotency_key TEXT PRIMARY KEY,
            transfer_id TEXT NOT NULL,
            trace_id TEXT NOT NULL,
            status TEXT NOT NULL,
            created_at TEXT NOT NULL
        );
        """
    )
    return conn


def get_active_artifact_id(
    db_path: Optional[Path] = None,
    *,
    tenant_id: Optional[str] = None,
) -> str:
    """Read or initialize active artifact ID in persistent SQLite/Firestore sandbox_state (per tenant scope)."""
    scope = _state_scope(tenant_id)
    if db_path is None and get_sandbox_state_backend() == "firestore":
        db = _get_firestore_db()
        ref = db.collection("sandbox_state").document(scope)
        snap = ref.get()
        if snap.exists:
            val = (snap.to_dict() or {}).get("active_artifact_id")
            if val in _ARTIFACTS:
                return str(val)
        default_id = get_default_artifact()
        ref.set({"active_artifact_id": default_id, "updated_at": _utc_now_iso()}, merge=True)
        return default_id

    target_db = db_path or get_sqlite_path()
    state_key = f"active_artifact_id:{scope}"
    with _STORE_LOCK:
        conn = _connect_sqlite(target_db)
        try:
            conn.execute("BEGIN IMMEDIATE;")
            row = conn.execute(
                "SELECT value FROM sandbox_state WHERE key = ?",
                (state_key,),
            ).fetchone()
            if row and row["value"] in _ARTIFACTS:
                conn.execute("COMMIT;")
                return str(row["value"])
            default_id = get_default_artifact()
            now_iso = _utc_now_iso()
            conn.execute(
                "INSERT OR REPLACE INTO sandbox_state(key, value, updated_at) VALUES (?, ?, ?)",
                (state_key, default_id, now_iso),
            )
            conn.execute("COMMIT;")
            return default_id
        except Exception:
            conn.execute("ROLLBACK;")
            raise
        finally:
            conn.close()


def get_last_staged_operation_id(
    db_path: Optional[Path] = None,
    *,
    tenant_id: Optional[str] = None,
) -> Optional[str]:
    """Read the last staged operation_id for a tenant scope (or None)."""
    scope = _state_scope(tenant_id)
    if db_path is None and get_sandbox_state_backend() == "firestore":
        db = _get_firestore_db()
        snap = db.collection("sandbox_state").document(scope).get()
        if snap.exists:
            op = (snap.to_dict() or {}).get("last_staged_operation_id")
            return str(op) if op else None
        return None

    target_db = db_path or get_sqlite_path()
    op_key = f"last_staged_operation_id:{scope}"
    with _STORE_LOCK:
        conn = _connect_sqlite(target_db)
        try:
            row = conn.execute(
                "SELECT value FROM sandbox_state WHERE key = ?",
                (op_key,),
            ).fetchone()
            return str(row["value"]) if row and row["value"] else None
        finally:
            conn.close()


def get_staged_modules(
    db_path: Optional[Path] = None,
    *,
    tenant_id: Optional[str] = None,
) -> Optional[list[str]]:
    """Read explicitly approved staged module names for a tenant scope, or None when unpinned."""
    scope = _state_scope(tenant_id)
    if db_path is None and get_sandbox_state_backend() == "firestore":
        db = _get_firestore_db()
        snap = db.collection("sandbox_state").document(scope).get()
        if snap.exists:
            mods = (snap.to_dict() or {}).get("staged_modules")
            return list(mods) if isinstance(mods, list) else None
        return None

    target_db = db_path or get_sqlite_path()
    mod_key = f"staged_modules:{scope}"
    with _STORE_LOCK:
        conn = _connect_sqlite(target_db)
        try:
            row = conn.execute(
                "SELECT value FROM sandbox_state WHERE key = ?",
                (mod_key,),
            ).fetchone()
            if row and row["value"]:
                parsed = json.loads(row["value"])
                return [str(x) for x in parsed] if isinstance(parsed, list) else None
            return None
        finally:
            conn.close()


def stage_artifact_in_store(
    artifact_id: str,
    operation_id: str,
    *,
    tenant_id: Optional[str] = None,
    staged_modules: Optional[list[str]] = None,
    artifact_digest: Optional[str] = None,
    db_path: Optional[Path] = None,
    logs_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Persistently switch active sandbox artifact for a tenant scope and record audit log."""
    norm_id = artifact_id.strip().lower()
    if norm_id not in _ARTIFACTS:
        raise ValueError(f"Unsupported artifact_id '{artifact_id}'")

    clean_modules: Optional[list[str]] = None
    if staged_modules is not None:
        valid_names = set(_LOGICAL_FILE_MAP.keys())
        clean_modules = sorted({Path(str(m).strip()).name for m in staged_modules if str(m).strip()})
        unknown = [m for m in clean_modules if m not in valid_names]
        if unknown:
            raise ValueError(f"Unsupported staged_modules: {', '.join(unknown)}")
        if artifact_digest and clean_modules and norm_id == "fixed":
            _, _, files_meta = _compute_artifact_hashes(_ARTIFACTS[norm_id])
            patch_digests = {
                f"transfers-demo-app/{_LOGICAL_FILE_MAP[m]}": files_meta[_LOGICAL_FILE_MAP[m]]["sha256"]
                for m in clean_modules
                if _LOGICAL_FILE_MAP[m] in files_meta
            }
            expected_digest = hashlib.sha256(
                json.dumps(patch_digests, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
            ).hexdigest()
            if artifact_digest.strip().lower() != expected_digest:
                raise ValueError("Supplied artifact_digest does not match reviewed fixed modules")

    scope = _state_scope(tenant_id)
    now_iso = _utc_now_iso()
    if db_path is None and get_sandbox_state_backend() == "firestore":
        db = _get_firestore_db()
        ref = db.collection("sandbox_state").document(scope)
        snap = ref.get()
        previous = (
            str((snap.to_dict() or {}).get("active_artifact_id"))
            if snap.exists and (snap.to_dict() or {}).get("active_artifact_id") in _ARTIFACTS
            else get_default_artifact()
        )
        ref.set(
            {
                "active_artifact_id": norm_id,
                "last_staged_operation_id": operation_id,
                "staged_modules": clean_modules,
                "updated_at": now_iso,
            },
            merge=True,
        )
    else:
        target_db = db_path or get_sqlite_path()
        state_key = f"active_artifact_id:{scope}"
        op_key = f"last_staged_operation_id:{scope}"
        mod_key = f"staged_modules:{scope}"

        with _STORE_LOCK:
            conn = _connect_sqlite(target_db)
            try:
                conn.execute("BEGIN IMMEDIATE;")
                row = conn.execute(
                    "SELECT value FROM sandbox_state WHERE key = ?",
                    (state_key,),
                ).fetchone()
                previous = str(row["value"]) if row and row["value"] in _ARTIFACTS else get_default_artifact()
                conn.execute(
                    "INSERT OR REPLACE INTO sandbox_state(key, value, updated_at) VALUES (?, ?, ?)",
                    (state_key, norm_id, now_iso),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO sandbox_state(key, value, updated_at) VALUES (?, ?, ?)",
                    (op_key, operation_id, now_iso),
                )
                if clean_modules is not None:
                    conn.execute(
                        "INSERT OR REPLACE INTO sandbox_state(key, value, updated_at) VALUES (?, ?, ?)",
                        (mod_key, json.dumps(clean_modules), now_iso),
                    )
                else:
                    conn.execute("DELETE FROM sandbox_state WHERE key = ?", (mod_key,))
                conn.execute("COMMIT;")
            except Exception:
                conn.execute("ROLLBACK;")
                raise
            finally:
                conn.close()

    runtime_sha, _, _ = _compute_artifact_hashes(_ARTIFACTS[norm_id])
    append_sandbox_log(
        service="artifact-stage",
        level="INFO",
        trace_id=f"stage-{operation_id}",
        message=(
            f"Staged sandbox artifact '{norm_id}' (previous='{previous}', "
            f"modules={clean_modules or 'all'}, runtime_sha={runtime_sha}, operation_id={operation_id})"
        ),
        artifact_id=norm_id,
        runtime_sha=runtime_sha,
        tenant_id=scope,
        logs_path=logs_path,
    )
    return {
        "ok": True,
        "artifact_id": norm_id,
        "previous_artifact_id": previous,
        "staged_modules": clean_modules,
        "runtime_sha": runtime_sha,
        "operation_id": operation_id,
        "tenant_scope": scope,
        "staged_at": now_iso,
    }


def append_sandbox_log(
    *,
    service: str,
    level: str,
    trace_id: str,
    message: str,
    transfer_id: Optional[str] = None,
    artifact_id: Optional[str] = None,
    runtime_sha: Optional[str] = None,
    tenant_id: Optional[str] = None,
    extra: Optional[dict[str, Any]] = None,
    extra_secrets: Optional[list[str]] = None,
    logs_path: Optional[Path] = None,
) -> dict[str, Any]:
    """Append a structured, PII-redacted JSONL log record."""
    target_logs = logs_path or get_logs_path()
    redacted_msg = redact_sensitive_text(message, extra_secrets=extra_secrets)
    now_dt = datetime.now(timezone.utc)
    entry: dict[str, Any] = {
        "log_id": f"LOG-SBX-{uuid.uuid4().hex[:8].upper()}",
        "ts": now_dt.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "created_epoch_ms": int(now_dt.timestamp() * 1000),
        "service": service,
        "level": level.upper(),
        "trace_id": trace_id,
        "message": redacted_msg,
    }
    if tenant_id:
        entry["tenant_id"] = tenant_id
    if transfer_id:
        entry["transfer_id"] = transfer_id
    if artifact_id:
        entry["artifact_id"] = artifact_id
    if runtime_sha:
        entry["runtime_sha"] = runtime_sha
    if extra:
        for k, v in extra.items():
            if isinstance(v, str):
                entry[k] = redact_sensitive_text(v, extra_secrets=extra_secrets)
            else:
                entry[k] = v

    if logs_path is None and get_sandbox_state_backend() == "firestore":
        db = _get_firestore_db()
        db.collection("sandbox_logs").document(entry["log_id"]).set(entry)
        return entry

    with _STORE_LOCK:
        target_logs.parent.mkdir(parents=True, exist_ok=True)
        with target_logs.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry, ensure_ascii=True) + "\n")
    return entry


def _matches_log_filters(
    item: dict[str, Any],
    *,
    tenant_id: Optional[str],
    trace_id: Optional[str],
    level: Optional[str],
) -> bool:
    if tenant_id and item.get("tenant_id") != tenant_id:
        return False
    if trace_id:
        clean_trace = trace_id.replace("trace-", "")
        item_trace = str(item.get("trace_id", ""))
        item_txn = str(item.get("transfer_id", ""))
        item_msg = str(item.get("message", ""))
        if (
            item_trace != trace_id
            and clean_trace not in item_trace
            and clean_trace not in item_txn
            and clean_trace not in item_msg
        ):
            return False
    if level and str(item.get("level", "")).upper() != level.strip().upper():
        return False
    return True


def query_sandbox_logs(
    *,
    trace_id: Optional[str] = None,
    level: Optional[str] = None,
    tenant_id: Optional[str] = None,
    limit: int = 50,
    logs_path: Optional[Path] = None,
) -> list[dict[str, Any]]:
    """Read structured logs newest-first from Firestore or JSONL with tenant/trace/level filters."""
    capped = max(1, min(limit, 500))
    if logs_path is None and get_sandbox_state_backend() == "firestore":
        from google.cloud import firestore  # type: ignore[import]

        db = _get_firestore_db()
        col = db.collection("sandbox_logs")
        if tenant_id:
            docs = col.where("tenant_id", "==", tenant_id).limit(300).stream()
        else:
            docs = col.order_by("created_epoch_ms", direction=firestore.Query.DESCENDING).limit(300).stream()
        items = [d.to_dict() for d in docs if isinstance(d.to_dict(), dict)]
        items.sort(key=lambda e: (int(e.get("created_epoch_ms") or 0), str(e.get("ts") or "")), reverse=True)
        filtered = [
            it for it in items
            if _matches_log_filters(it, tenant_id=tenant_id, trace_id=trace_id, level=level)
        ]
        return filtered[:capped]

    target_logs = logs_path or get_logs_path()
    if not target_logs.exists():
        return []
    try:
        lines = target_logs.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []

    parsed: list[dict[str, Any]] = []
    for line in reversed(lines):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not _matches_log_filters(item, tenant_id=tenant_id, trace_id=trace_id, level=level):
            continue
        parsed.append(item)
        if len(parsed) >= capped:
            break
    return parsed


def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "transfer_id": row["transfer_id"],
        "trace_id": row["trace_id"],
        "tenant_id": row["tenant_id"],
        "idempotency_key": row["idempotency_key"],
        "amount_minor": int(row["amount_minor"]),
        "fee_minor": int(row["fee_minor"]),
        "amount": float(row["amount"]),
        "fee": float(row["fee"]),
        "currency": row["currency"],
        "transfer_type": row["transfer_type"],
        "type": row["transfer_type"].upper(),
        "tier": row["tier"],
        "status": row["status"],
        "http_status": int(row["http_status"]),
        "ok": bool(row["ok"]),
        "artifact_id": row["artifact_id"],
        "runtime_sha": row["runtime_sha"],
        "evaluated_clock_utc": row["evaluated_clock_utc"],
        "evaluated_clock_ist": row["evaluated_clock_ist"],
        "masked_account": row["masked_account"],
        "sender_account": row["masked_account"],
        "beneficiary_account": row["masked_account"],
        "error_code": row["error_code"],
        "error_message": row["error_message"],
        "culprit_file": row["culprit_file"],
        "culprit_line": row["culprit_line"],
        "log_ids": json.loads(row["log_ids_json"] or "[]"),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def get_sandbox_transaction(
    transfer_id: str,
    *,
    tenant_id: Optional[str] = None,
    db_path: Optional[Path] = None,
) -> Optional[dict[str, Any]]:
    """Fetch a masked persisted transfer record by transfer_id from Firestore or SQLite."""
    if db_path is None and get_sandbox_state_backend() == "firestore":
        db = _get_firestore_db()
        snap = db.collection("sandbox_transfers").document(transfer_id.strip().upper()).get()
        if not snap.exists:
            return None
        rec = dict(snap.to_dict() or {})
        if tenant_id and str(rec.get("tenant_id") or "") != tenant_id:
            return None
        rec.setdefault("type", str(rec.get("transfer_type", "same_day")).upper())
        return rec

    target_db = db_path or get_sqlite_path()
    with _STORE_LOCK:
        conn = _connect_sqlite(target_db)
        try:
            if tenant_id:
                row = conn.execute(
                    "SELECT * FROM transfers WHERE UPPER(transfer_id) = UPPER(?) AND tenant_id = ?",
                    (transfer_id, tenant_id),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT * FROM transfers WHERE UPPER(transfer_id) = UPPER(?)",
                    (transfer_id,),
                ).fetchone()
            return _row_to_record(row) if row else None
        finally:
            conn.close()


def _extract_culprit_location(exc: BaseException, artifact_id: str) -> tuple[str, int, str]:
    tb = traceback.extract_tb(exc.__traceback__)
    for frame in reversed(tb):
        fname = Path(frame.filename).name
        if fname in _LOGICAL_FILE_MAP:
            return _LOGICAL_FILE_MAP[fname], int(frame.lineno or 1), frame.name
    if tb:
        last = tb[-1]
        return f"artifacts/{artifact_id}/{Path(last.filename).name}", int(last.lineno or 1), last.name
    return "app/transfers/cutoff.py", 1, "validate_transfer_cutoff"


def execute_sandbox_transaction(
    req: SandboxTransferRequest,
    *,
    headers: Optional[dict[str, str]] = None,
    force_artifact_id: Optional[str] = None,
    persist: bool = True,
    db_path: Optional[Path] = None,
    logs_path: Optional[Path] = None,
) -> SandboxTransactionResult:
    """Execute a transaction against the active or forced reviewed artifact bundle."""
    target_db = db_path or get_sqlite_path()
    headers = headers or {}

    if force_artifact_id is not None:
        artifact_id = force_artifact_id
    else:
        artifact_id = get_active_artifact_id(db_path=db_path, tenant_id=req.tenant_id)
        if req.artifact_id is not None and req.artifact_id != artifact_id:
            raise ArtifactNotStagedError(
                f"Requested artifact '{req.artifact_id}' is not staged; active artifact is '{artifact_id}'"
            )

    bundle = _ARTIFACTS[artifact_id]
    bad_bundle = _ARTIFACTS["bad"]
    staged_mods = (
        get_staged_modules(db_path=db_path, tenant_id=req.tenant_id)
        if force_artifact_id is None and artifact_id == "fixed"
        else None
    )

    def _mod_for(filename: str, attr: str) -> Any:
        if staged_mods is not None and len(staged_mods) > 0 and filename not in staged_mods:
            return getattr(bad_bundle, attr)
        return getattr(bundle, attr)

    runtime_sha, _, _ = _compute_effective_artifact_hashes(artifact_id, staged_mods)
    clock_dt, clock_utc_iso, clock_ist_iso = resolve_clock(req.clock_case, req.clock_override_utc)

    transfer_id = f"TXN-SBX-{uuid.uuid4().hex[:8].upper()}"
    trace_id = f"trace-{transfer_id}"
    now_iso = _utc_now_iso()
    amount_inr = round(req.amount_minor / 100.0, 2)
    calc_mod = _mod_for("calculator.py", "calculator")
    idem_mod = _mod_for("idempotency.py", "idempotency")
    limit_mod = _mod_for("daily_limit.py", "daily_limit")
    cutoff_mod = _mod_for("cutoff.py", "cutoff")
    sms_mod = _mod_for("sms.py", "sms")
    computed_fee_minor = calc_mod.calculate_transfer_fee_minor(req.amount_minor, tier=req.tier)
    computed_fee_inr = round(computed_fee_minor / 100.0, 2)
    sensitive_inputs = [req.sender_account, req.beneficiary_account]
    extracted_key = idem_mod.extract_idempotency_key(headers, key=req.idempotency_key)
    scoped_idem_key = f"{_state_scope(req.tenant_id)}::{extracted_key}" if extracted_key else None
    log_ids: list[str] = []

    if persist:
        gw_log = append_sandbox_log(
            service="api-gateway",
            level="INFO",
            trace_id=trace_id,
            transfer_id=transfer_id,
            artifact_id=artifact_id,
            runtime_sha=runtime_sha,
            tenant_id=_state_scope(req.tenant_id),
            message=(
                f"POST /api/sandbox/transactions transfer_id={transfer_id} amount_minor={req.amount_minor} "
                f"tier={req.tier} type={req.transfer_type} clock_utc={clock_utc_iso} "
                f"clock_ist={clock_ist_iso} account=[ACCT_REDACTED]"
            ),
            extra={
                "evaluated_clock_utc": clock_utc_iso,
                "evaluated_clock_ist": clock_ist_iso,
                "computed_fee_minor": computed_fee_minor,
            },
            extra_secrets=sensitive_inputs,
            logs_path=logs_path,
        )
        log_ids.append(gw_log["log_id"])

    reserved_key = False
    is_duplicate_error = False

    try:
        # 1. Atomic Idempotency Reservation + Validation
        if extracted_key and scoped_idem_key:
            existing_keys: set[str] = set()
            if persist:
                if db_path is None and get_sandbox_state_backend() == "firestore":
                    from google.cloud import firestore  # type: ignore[import]

                    db = _get_firestore_db()
                    idem_doc_id = hashlib.sha256(scoped_idem_key.encode("utf-8")).hexdigest()
                    idem_ref = db.collection("sandbox_idempotency").document(idem_doc_id)

                    @firestore.transactional
                    def _reserve_idem(txn: Any) -> bool:
                        snap = idem_ref.get(transaction=txn)
                        if snap.exists:
                            return False
                        txn.set(
                            idem_ref,
                            {
                                "idempotency_key": scoped_idem_key,
                                "tenant_id": _state_scope(req.tenant_id),
                                "transfer_id": transfer_id,
                                "trace_id": trace_id,
                                "status": "RESERVED",
                                "created_at": now_iso,
                            },
                        )
                        return True

                    if _reserve_idem(db.transaction()):
                        reserved_key = True
                    else:
                        existing_keys.add(extracted_key)
                else:
                    with _STORE_LOCK:
                        conn = _connect_sqlite(target_db)
                        try:
                            conn.execute("BEGIN IMMEDIATE;")
                            row = conn.execute(
                                "SELECT transfer_id FROM idempotency_keys WHERE idempotency_key = ?",
                                (scoped_idem_key,),
                            ).fetchone()
                            if row is not None:
                                existing_keys.add(extracted_key)
                                conn.execute("ROLLBACK;")
                            else:
                                conn.execute(
                                    "INSERT INTO idempotency_keys(idempotency_key, transfer_id, trace_id, status, created_at) "
                                    "VALUES (?, ?, ?, ?, ?)",
                                    (scoped_idem_key, transfer_id, trace_id, "RESERVED", now_iso),
                                )
                                conn.execute("COMMIT;")
                                reserved_key = True
                        except Exception:
                            conn.execute("ROLLBACK;")
                            raise
                        finally:
                            conn.close()
            idem_mod.check_idempotency_key(
                headers,
                key=req.idempotency_key,
                processed_keys=existing_keys,
            )

        # 2. Daily Limit Check
        limit_mod.check_daily_limit(amount_inr, current_daily_total=0.0)

        # 3. Same-Day / NEFT / RTGS Cutoff Check
        if req.transfer_type in ("same_day", "neft", "rtgs"):
            cutoff_mod.validate_transfer_cutoff(clock_dt)

        # 4. SMS Notification
        sms_mod.send_sms_notification(
            "[PHONE_REDACTED]",
            f"Debited INR {amount_inr:.2f} (fee INR {computed_fee_inr:.2f}) for {transfer_id}",
            trace_id=trace_id,
        )

        if persist:
            done_log = append_sandbox_log(
                service="transfers",
                level="INFO",
                trace_id=trace_id,
                transfer_id=transfer_id,
                artifact_id=artifact_id,
                runtime_sha=runtime_sha,
                tenant_id=_state_scope(req.tenant_id),
                message=(
                    f"Transfer {transfer_id} COMPLETED on artifact={artifact_id}: "
                    f"amount_minor={req.amount_minor} fee_minor={computed_fee_minor} "
                    f"clock_utc={clock_utc_iso} clock_ist={clock_ist_iso}"
                ),
                extra={
                    "evaluated_clock_utc": clock_utc_iso,
                    "evaluated_clock_ist": clock_ist_iso,
                },
                extra_secrets=sensitive_inputs,
                logs_path=logs_path,
            )
            log_ids.append(done_log["log_id"])

        result = SandboxTransactionResult(
            ok=True,
            status="COMPLETED",
            http_status=200,
            transfer_id=transfer_id,
            trace_id=trace_id,
            amount_minor=req.amount_minor,
            fee_minor=computed_fee_minor,
            currency=settings.base_currency,
            transfer_type=req.transfer_type,
            tier=req.tier,
            artifact_id=artifact_id,
            runtime_sha=runtime_sha,
            evaluated_clock_utc=clock_utc_iso,
            evaluated_clock_ist=clock_ist_iso,
            log_ids=log_ids,
            deduplicated=False,
        )

    except Exception as exc:
        culprit_file, culprit_line, func_name = _extract_culprit_location(exc, artifact_id)
        exc_name = exc.__class__.__name__
        if exc_name == "CutoffExceededException":
            status = "REJECTED_CUTOFF"
            http_status = 400
        elif exc_name == "DailyLimitExceededException":
            status = "REJECTED_LIMIT"
            http_status = 422
        elif exc_name == "DuplicateRequestException":
            status = "REJECTED_DUPLICATE"
            http_status = 409
            is_duplicate_error = True
        else:
            status = "FAILED"
            http_status = 502

        safe_err_msg = redact_sensitive_text(str(exc), extra_secrets=sensitive_inputs)
        if persist:
            service_name = culprit_file.split("/")[1] if "/" in culprit_file else "transfers"
            err_log = append_sandbox_log(
                service=service_name,
                level="ERROR",
                trace_id=trace_id,
                transfer_id=transfer_id,
                artifact_id=artifact_id,
                runtime_sha=runtime_sha,
                tenant_id=_state_scope(req.tenant_id),
                message=(
                    f"{exc_name} on {transfer_id} in {culprit_file}:{culprit_line} ({func_name}): "
                    f"{safe_err_msg} [clock_utc={clock_utc_iso}, clock_ist={clock_ist_iso}]"
                ),
                extra={
                    "file": culprit_file,
                    "line": culprit_line,
                    "exception": exc_name,
                    "error_code": exc_name,
                    "evaluated_clock_utc": clock_utc_iso,
                    "evaluated_clock_ist": clock_ist_iso,
                },
                extra_secrets=sensitive_inputs,
                logs_path=logs_path,
            )
            log_ids.append(err_log["log_id"])

        result = SandboxTransactionResult(
            ok=False,
            status=status,
            http_status=http_status,
            transfer_id=transfer_id,
            trace_id=trace_id,
            amount_minor=req.amount_minor,
            fee_minor=0,
            currency=settings.base_currency,
            transfer_type=req.transfer_type,
            tier=req.tier,
            artifact_id=artifact_id,
            runtime_sha=runtime_sha,
            evaluated_clock_utc=clock_utc_iso,
            evaluated_clock_ist=clock_ist_iso,
            error_code=exc_name,
            error_message=safe_err_msg,
            culprit_file=culprit_file,
            culprit_line=culprit_line,
            log_ids=log_ids,
            deduplicated=is_duplicate_error,
        )

    if persist:
        fee_inr = round(result.fee_minor / 100.0, 2)
        if db_path is None and get_sandbox_state_backend() == "firestore":
            db = _get_firestore_db()
            rec_doc = {
                "transfer_id": result.transfer_id,
                "trace_id": result.trace_id,
                "tenant_id": req.tenant_id,
                "idempotency_key": extracted_key if not is_duplicate_error else None,
                "amount_minor": int(result.amount_minor),
                "fee_minor": int(result.fee_minor),
                "amount": float(amount_inr),
                "fee": float(fee_inr),
                "currency": result.currency,
                "transfer_type": result.transfer_type,
                "type": result.transfer_type.upper(),
                "tier": result.tier,
                "status": result.status,
                "http_status": int(result.http_status),
                "ok": bool(result.ok),
                "artifact_id": result.artifact_id,
                "runtime_sha": result.runtime_sha,
                "evaluated_clock_utc": result.evaluated_clock_utc,
                "evaluated_clock_ist": result.evaluated_clock_ist,
                "masked_account": "[ACCT_REDACTED]",
                "sender_account": "[ACCT_REDACTED]",
                "beneficiary_account": "[ACCT_REDACTED]",
                "error_code": result.error_code,
                "error_message": result.error_message,
                "culprit_file": result.culprit_file,
                "culprit_line": result.culprit_line,
                "log_ids": list(result.log_ids),
                "created_at": now_iso,
                "updated_at": now_iso,
            }
            db.collection("sandbox_transfers").document(result.transfer_id).set(rec_doc)
            if reserved_key and scoped_idem_key:
                idem_doc_id = hashlib.sha256(scoped_idem_key.encode("utf-8")).hexdigest()
                db.collection("sandbox_idempotency").document(idem_doc_id).set(
                    {"status": result.status, "updated_at": now_iso},
                    merge=True,
                )
        else:
            with _STORE_LOCK:
                conn = _connect_sqlite(target_db)
                try:
                    conn.execute("BEGIN IMMEDIATE;")
                    conn.execute(
                        """
                        INSERT INTO transfers(
                            transfer_id, trace_id, tenant_id, idempotency_key,
                            amount_minor, fee_minor, amount, fee, currency,
                            transfer_type, tier, status, http_status, ok,
                            artifact_id, runtime_sha, evaluated_clock_utc, evaluated_clock_ist,
                            masked_account, error_code, error_message, culprit_file, culprit_line,
                            log_ids_json, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            result.transfer_id,
                            result.trace_id,
                            req.tenant_id,
                            extracted_key if not is_duplicate_error else None,
                            result.amount_minor,
                            result.fee_minor,
                            amount_inr,
                            fee_inr,
                            result.currency,
                            result.transfer_type,
                            result.tier,
                            result.status,
                            result.http_status,
                            1 if result.ok else 0,
                            result.artifact_id,
                            result.runtime_sha,
                            result.evaluated_clock_utc,
                            result.evaluated_clock_ist,
                            "[ACCT_REDACTED]",
                            result.error_code,
                            result.error_message,
                            result.culprit_file,
                            result.culprit_line,
                            json.dumps(result.log_ids),
                            now_iso,
                            now_iso,
                        ),
                    )
                    if reserved_key and scoped_idem_key:
                        conn.execute(
                            "UPDATE idempotency_keys SET status = ? WHERE idempotency_key = ?",
                            (result.status, scoped_idem_key),
                        )
                    conn.execute("COMMIT;")
                except Exception:
                    conn.execute("ROLLBACK;")
                    raise
                finally:
                    conn.close()

    return result


def run_sandbox_regression(
    req: SandboxRegressionRequest,
    *,
    db_path: Optional[Path] = None,
    logs_path: Optional[Path] = None,
) -> SandboxRegressionResult:
    """Run real pytest suite and before/after same-input execution."""
    target_db = db_path or get_sqlite_path()
    test_file = _SERVICE_ROOT / "tests" / "test_sandbox_service.py"

    if os.environ.get("SANDBOX_REGRESSION_SUBPROCESS") == "1":
        pytest_passed = False
        pytest_summary = "Skipped recursive pytest invocation inside regression subprocess."
    else:
        env = dict(os.environ)
        for noisy_var in (
            "PYTEST_CURRENT_TEST",
            "SANDBOX_SQLITE_PATH",
            "SANDBOX_LOGS_PATH",
            "SANDBOX_SHARED_SECRET",
            "SANDBOX_DEFAULT_ARTIFACT",
        ):
            env.pop(noisy_var, None)
        env["SANDBOX_REGRESSION_SUBPROCESS"] = "1"
        env["SANDBOX_MODE"] = "local"
        env["SANDBOX_STATE_BACKEND"] = "sqlite"
        env["PYTHONPATH"] = str(_SERVICE_ROOT)
        proc = subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(test_file)],
            cwd=str(_SERVICE_ROOT),
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        pytest_passed = proc.returncode == 0
        combined = "\n".join(part for part in (proc.stdout.strip(), proc.stderr.strip()) if part)
        pytest_summary = combined[-1000:] if combined else f"pytest exit code {proc.returncode}"

    before_input = req.baseline_input.model_copy(
        update={
            "idempotency_key": f"{req.fresh_idempotency_key}:before",
            "artifact_id": None,
        }
    )
    after_input = req.baseline_input.model_copy(
        update={
            "idempotency_key": req.fresh_idempotency_key,
            "artifact_id": None,
        }
    )

    before_res = execute_sandbox_transaction(
        before_input,
        force_artifact_id="bad",
        persist=False,
    )
    # Evaluate after_outcome against the tenant's CURRENTLY ACTIVE staged state
    # (never blindly forcing artifact_id="fixed") so unstaged or wrongly staged state fails cleanly.
    after_res = execute_sandbox_transaction(
        after_input,
        force_artifact_id=None,
        persist=True,
        db_path=db_path,
        logs_path=logs_path,
    )
    ledger_record = (
        get_sandbox_transaction(after_res.transfer_id, tenant_id=req.baseline_input.tenant_id, db_path=db_path)
        or after_res.model_dump()
    )

    same_input_verified = False
    before_fee_anomaly = (
        before_res.transfer_type in {"same_day", "standard"}
        and before_res.fee_minor != _expected_fee_minor(before_res.amount_minor, before_res.tier)
    )
    after_fee_ok = (
        after_res.transfer_type not in {"same_day", "standard"}
        or after_res.fee_minor == _expected_fee_minor(after_res.amount_minor, after_res.tier)
    )
    before_failed = (before_res.ok is False) or before_fee_anomaly
    after_passed = (after_res.ok is True) and after_fee_ok and (after_res.artifact_id == req.artifact_id)
    same_input_verified = bool(before_failed and after_passed)
    passed = bool(pytest_passed and same_input_verified)
    return SandboxRegressionResult(
        passed=passed,
        artifact_id=after_res.artifact_id,
        runtime_sha=after_res.runtime_sha,
        pytest_passed=pytest_passed,
        pytest_summary=pytest_summary,
        before_outcome=before_res.model_dump(),
        after_outcome=after_res.model_dump(),
        same_input_verified=same_input_verified,
        trace_id=after_res.trace_id,
        ledger_record=ledger_record,
        verified_at=_utc_now_iso(),
    )
