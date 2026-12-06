"""Durable transactional state store (SQLite local + Firestore hosted)."""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Optional

from causecall.contracts import (
    ActionKind,
    CanonicalEventEnvelope,
    DemoSessionInfo,
    EffectStatus,
    EventType,
    IncidentRecord,
    IncidentStatus,
    OperationRecord,
    OperationStatus,
    ProposalDecisionRequest,
    ProposalRecord,
    RuntimeQuotaConfig,
    RuntimeQuotaUpdateRequest,
    SandboxRegressionResult,
    TypedArtifact,
    canonical_json_dumps,
    compute_canonical_action_hash,
)
from causecall.ports import StateStore
from engine.pii_guard import get_pii_guard
from engine.schemas import PolicyAction, Severity

logger = logging.getLogger("causecall.store")

_EDITABLE_PROPOSAL_FIELDS = {
    "severity",
    "assignee",
    "owner_team",
    "title",
    "description",
    "target_repo",
    "target_jira_project",
}

_AMBIGUOUS_PHRASES = {
    "yes",
    "yeah",
    "yep",
    "ok",
    "okay",
    "sure",
    "fine",
    "maybe",
    "hmm",
    "uh huh",
    "uh-huh",
    "probably",
    "i guess",
    "i think so",
    "not sure",
    "hold on",
    "wait",
    "hang on",
    "what",
    "no",
    "cancel",
    "stop",
    "later",
}

_EXPLICIT_CONFIRM_TOKENS = (
    "confirm",
    "approve",
    "approved",
    "confirmed",
    "execute approved",
    "go ahead and approve",
    "yes confirm",
    "yes approve",
)


class StoreError(Exception):
    status_code: int = 500


class StoreConflictError(StoreError):
    status_code: int = 409


class StoreNotFoundError(StoreError):
    status_code: int = 404


class StoreForbiddenError(StoreError):
    status_code: int = 403


class StoreValidationError(StoreError):
    status_code: int = 400


class StoreQuotaError(StoreError):
    status_code: int = 429


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat().replace("+00:00", "Z")


def _parse_iso(ts: str) -> datetime:
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def validate_confirmation_phrase(phrase: Optional[str]) -> None:
    """Reject ambiguous voice confirmation phrases; None (explicit UI challenge submit) is allowed."""
    if phrase is None:
        return
    normalized = " ".join(phrase.strip().lower().split())
    stripped = normalized.strip(".,!?;:\"' ")
    if not stripped or stripped in _AMBIGUOUS_PHRASES:
        raise StoreValidationError(
            "Ambiguous confirmation phrase; please explicitly say 'confirm' or 'approve' with the action details"
        )
    if any(
        tok in stripped for tok in ("maybe", "not sure", "wait", "hold on", "cancel", "reject", "don't", "do not")
    ) or re.search(r"\bno\b", stripped):
        raise StoreValidationError(
            "Uncertain or negative confirmation phrase rejected; explicit confirmation required"
        )
    if not any(tok in stripped for tok in _EXPLICIT_CONFIRM_TOKENS):
        raise StoreValidationError(
            "Confirmation phrase must explicitly include 'confirm' or 'approve'"
        )


def effects_for_action_kind(action_kind: ActionKind) -> dict[str, EffectStatus]:
    """Return initial ordered effect status map for an action kind."""
    if action_kind == ActionKind.CREATE_GITHUB_ISSUE:
        keys = ["github_issue"]
    elif action_kind == ActionKind.CREATE_JIRA_TICKET:
        keys = ["jira_ticket"]
    elif action_kind == ActionKind.CREATE_REMEDIATION_PR:
        keys = ["github_pr"]
    elif action_kind == ActionKind.STAGE_FIXED_ARTIFACT:
        keys = ["sandbox_stage"]
    else:
        keys = ["github_issue", "jira_ticket", "github_pr", "sandbox_stage"]
    return {k: EffectStatus.PENDING for k in keys}


def build_readback_text(proposal_payload: dict[str, Any], action_revision: int, challenge_id: str, incident_id: str) -> str:
    """Deterministic canonical read-back text (never model-paraphrased)."""
    effects = ", ".join(proposal_payload.get("effects") or [])
    return (
        f"Action proposal revision {action_revision} for incident {incident_id}: "
        f"severity {proposal_payload.get('severity')}, assignee {proposal_payload.get('assignee')}, "
        f"owner team {proposal_payload.get('owner_team')}, target repository {proposal_payload.get('target_repo')}, "
        f"Jira project {proposal_payload.get('target_jira_project')}, "
        f"fixed artifact {proposal_payload.get('fixed_artifact_id', 'fixed')}. "
        f"Planned effects: {effects}. Challenge code {challenge_id}. "
        f"Confirm or approve to execute, or edit or reject to cancel."
    )


def compute_challenge_hash(challenge_id: str, canonical_hash: str, session_id: str) -> str:
    return hashlib.sha256(
        canonical_json_dumps(
            {
                "challenge_id": challenge_id,
                "canonical_hash": canonical_hash,
                "session_id": session_id,
            }
        ).encode("utf-8")
    ).hexdigest()


def _is_expired(expires_at: str, now_iso: Optional[str] = None) -> bool:
    try:
        ref = _parse_iso(now_iso) if now_iso else _utc_now()
        return _parse_iso(expires_at) <= ref
    except ValueError:
        return True


def _session_is_active(session: DemoSessionInfo, now_iso: str) -> bool:
    if _is_expired(session.expires_at, now_iso):
        return False
    if session.idle_expires_at and _is_expired(session.idle_expires_at, now_iso):
        return False
    return True


def _max_concurrent_sessions() -> int:
    return max(1, int(os.getenv("CAUSECALL_MAX_CONCURRENT_SESSIONS", "6")))


def _max_daily_sessions() -> int:
    return max(1, int(os.getenv("CAUSECALL_MAX_DAILY_SESSIONS", "30")))


def _max_attachments_count() -> int:
    return max(1, int(os.getenv("CAUSECALL_MAX_ATTACHMENTS_COUNT", "5")))


def _max_attachment_bytes() -> int:
    return max(1024, int(os.getenv("CAUSECALL_MAX_ATTACHMENT_BYTES", str(2 * 1024 * 1024))))


def _max_total_attachment_bytes() -> int:
    return max(1024, int(os.getenv("CAUSECALL_MAX_TOTAL_ATTACHMENT_BYTES", str(10 * 1024 * 1024))))


def _utc_day_key(now_iso: Optional[str] = None) -> str:
    dt = _parse_iso(now_iso) if now_iso else _utc_now()
    return dt.strftime("%Y-%m-%d")


def _apply_session_quota_delta(
    session: DemoSessionInfo,
    *,
    turns: int = 0,
    voice_seconds: int = 0,
    tool_calls: int = 0,
    argon_calls: int = 0,
    reasoning_calls: int = 0,
    for_verification: bool = False,
    config: Optional[RuntimeQuotaConfig] = None,
    daily_voice_seconds_used: int = 0,
) -> DemoSessionInfo:
    if config is not None and config.emergency_shutdown:
        raise StoreQuotaError("Service temporarily paused by administrator kill switch.")
    if turns > 0:
        if session.quota_turns_remaining < turns or (
            config is not None and session.turns_used + turns > config.turns_per_session_limit
        ):
            raise StoreQuotaError("Session turn quota exhausted")
    if voice_seconds > 0:
        if config is not None and not config.voice_enabled:
            raise StoreQuotaError("Voice mode is temporarily disabled by administrator.")
        if session.quota_voice_seconds_remaining < voice_seconds or (
            config is not None and session.voice_seconds_used + voice_seconds > config.voice_seconds_per_session_limit
        ):
            raise StoreQuotaError("Session voice quota exhausted")
        if config is not None and daily_voice_seconds_used + voice_seconds > config.daily_voice_seconds_limit:
            raise StoreQuotaError("Aggregate daily voice quota exhausted")
    if tool_calls > 0:
        if session.tool_calls_used + tool_calls > session.tool_calls_limit:
            raise StoreQuotaError("Session tool call budget exhausted")
        if not for_verification:
            non_ver_cap = max(0, session.tool_calls_limit - session.verification_calls_reserved)
            if session.tool_calls_used + tool_calls > non_ver_cap:
                raise StoreQuotaError(
                    "Session tool call budget reached non-verification limit; remaining calls reserved for verification"
                )
    if reasoning_calls > 0:
        eff_reasoning_limit = (
            min(session.reasoning_calls_limit, config.reasoning_attempts_per_session_limit)
            if config is not None
            else session.reasoning_calls_limit
        )
        if session.reasoning_calls_used + reasoning_calls > eff_reasoning_limit:
            raise StoreQuotaError("Session reasoning provider attempt budget exhausted")
    if argon_calls > 0:
        eff_argon_limit = (
            min(session.argon_calls_limit, config.complex_escalations_per_session_limit)
            if config is not None
            else session.argon_calls_limit
        )
        if session.argon_calls_used + argon_calls > eff_argon_limit:
            raise StoreQuotaError("Session Argon reasoning call budget exhausted")
    return session.model_copy(
        update={
            "quota_turns_remaining": max(0, session.quota_turns_remaining - turns),
            "quota_voice_seconds_remaining": max(0, session.quota_voice_seconds_remaining - voice_seconds),
            "turns_used": session.turns_used + max(0, turns),
            "voice_seconds_used": session.voice_seconds_used + max(0, voice_seconds),
            "tool_calls_used": session.tool_calls_used + max(0, tool_calls),
            "reasoning_calls_used": session.reasoning_calls_used + max(0, reasoning_calls),
            "argon_calls_used": session.argon_calls_used + max(0, argon_calls),
        }
    )


def _prepare_proposal_decision(
    *,
    proposal: ProposalRecord,
    incident: IncidentRecord,
    actor_id: str,
    session_id: str,
    decision: ProposalDecisionRequest,
    now_iso: str,
    ttl_seconds: int = 900,
) -> tuple[ProposalRecord, Optional[ProposalRecord], Optional[OperationRecord], IncidentRecord]:
    """Validate CAS invariants and compute state transitions without performing any I/O."""
    if proposal.status != "pending":
        raise StoreConflictError(
            f"Proposal {proposal.proposal_id} is '{proposal.status}' and cannot accept '{decision.decision}'"
        )
    if _is_expired(proposal.expires_at, now_iso):
        raise StoreConflictError(f"Proposal {proposal.proposal_id} has expired")

    if decision.decision == "approve":
        if incident.policy_action in {PolicyAction.ABSTAIN, PolicyAction.ESCALATE_SECURITY}:
            raise StoreConflictError(
                f"Cannot execute proposal while incident policy_action is {incident.policy_action.value}"
            )
        if not incident.verified_report_ref:
            raise StoreConflictError("Cannot approve proposal on an incident without verified root cause evidence")

    if proposal.actor_id != actor_id or proposal.session_id != session_id:
        raise StoreForbiddenError("Proposal is bound to a different actor or session")

    if decision.challenge_id != proposal.challenge_id:
        raise StoreConflictError("Challenge ID mismatch")
    if decision.expected_incident_revision != proposal.incident_revision:
        raise StoreConflictError(
            f"Stale incident_revision: expected {decision.expected_incident_revision}, proposal bound to {proposal.incident_revision}"
        )
    if decision.expected_action_revision != proposal.action_revision:
        raise StoreConflictError(
            f"Stale action_revision: expected {decision.expected_action_revision}, proposal is at {proposal.action_revision}"
        )
    if not hmac.compare_digest(decision.expected_hash, proposal.canonical_hash):
        raise StoreConflictError("Expected canonical action hash mismatch")
    if incident.revision != proposal.incident_revision:
        raise StoreConflictError(
            f"Incident revision changed ({incident.revision} != {proposal.incident_revision}); proposal is stale"
        )

    recomputed_hash = compute_canonical_action_hash(
        tenant_id=proposal.tenant_id,
        actor_id=proposal.actor_id,
        session_id=proposal.session_id,
        incident_id=proposal.incident_id,
        incident_revision=proposal.incident_revision,
        action_revision=proposal.action_revision,
        evidence_ref=proposal.evidence_ref,
        action_kind=proposal.action_kind.value,
        canonical_payload=proposal.canonical_payload,
        expires_at=proposal.expires_at,
    )
    if not hmac.compare_digest(recomputed_hash, proposal.canonical_hash):
        raise StoreConflictError("Proposal canonical hash integrity check failed")

    if decision.decision == "reject":
        rejected = proposal.model_copy(update={"status": "rejected"})
        next_inc = incident.model_copy(
            update={
                "status": IncidentStatus.ROOT_CAUSE_VERIFIED,
                "revision": incident.revision + 1,
                "updated_at": now_iso,
            }
        )
        return rejected, None, None, next_inc

    if decision.decision == "edit":
        if not decision.edits or not isinstance(decision.edits, dict):
            raise StoreValidationError("Edit decision requires a non-empty 'edits' object")
        bad_keys = set(decision.edits.keys()) - _EDITABLE_PROPOSAL_FIELDS
        if bad_keys:
            raise StoreValidationError(f"Non-editable proposal fields: {', '.join(sorted(bad_keys))}")

        from causecall.integrations.providers import get_allowed_github_repos, get_allowed_jira_projects

        guard = get_pii_guard()
        new_payload = dict(proposal.canonical_payload)
        for key, raw_val in decision.edits.items():
            if raw_val is None:
                continue
            val = str(raw_val).strip()
            if not val:
                raise StoreValidationError(f"Edited field '{key}' cannot be empty")
            if key == "title":
                val = guard.scrub(val, max_chars=200).scrubbed_text
            elif key == "description":
                val = guard.scrub(val, max_chars=2000).scrubbed_text
            elif key == "assignee":
                val = guard.scrub(val, max_chars=128).scrubbed_text
            elif key == "owner_team":
                val = guard.scrub(val, max_chars=64).scrubbed_text
            elif key == "severity":
                if val not in {"P1", "P2", "P3", "P4"}:
                    raise StoreValidationError(f"Invalid severity '{val}'")
            elif key == "target_repo":
                if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", val):
                    raise StoreValidationError(f"Invalid target_repo '{val}'")
                allowed_repos = get_allowed_github_repos()
                if allowed_repos and val not in allowed_repos:
                    raise StoreForbiddenError(f"Repository '{val}' is not in configured allowlist")
            elif key == "target_jira_project":
                val = val.upper()
                if not re.fullmatch(r"[A-Z0-9_]{1,32}", val):
                    raise StoreValidationError(f"Invalid target_jira_project '{val}'")
                allowed_jira = get_allowed_jira_projects()
                if allowed_jira and val not in allowed_jira:
                    raise StoreForbiddenError(f"Jira project '{val}' is not in configured allowlist")
            new_payload[key] = val

        new_proposal_id = f"PROP-{uuid.uuid4().hex[:10]}"
        new_challenge_id = f"CHG-{secrets.token_hex(6)}"
        new_action_rev = proposal.action_revision + 1
        new_expires_at = (_parse_iso(now_iso) + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z")
        new_hash = compute_canonical_action_hash(
            tenant_id=proposal.tenant_id,
            actor_id=proposal.actor_id,
            session_id=proposal.session_id,
            incident_id=proposal.incident_id,
            incident_revision=proposal.incident_revision,
            action_revision=new_action_rev,
            evidence_ref=proposal.evidence_ref,
            action_kind=proposal.action_kind.value,
            canonical_payload=new_payload,
            expires_at=new_expires_at,
        )
        new_challenge_hash = compute_challenge_hash(new_challenge_id, new_hash, proposal.session_id)
        new_readback = build_readback_text(new_payload, new_action_rev, new_challenge_id, proposal.incident_id)

        old_edited = proposal.model_copy(
            update={"status": "edited", "superseded_by": new_proposal_id}
        )
        new_proposal = ProposalRecord(
            proposal_id=new_proposal_id,
            incident_id=proposal.incident_id,
            tenant_id=proposal.tenant_id,
            actor_id=proposal.actor_id,
            session_id=proposal.session_id,
            incident_revision=proposal.incident_revision,
            action_revision=new_action_rev,
            evidence_ref=proposal.evidence_ref,
            action_kind=proposal.action_kind,
            canonical_payload=new_payload,
            canonical_hash=new_hash,
            challenge_id=new_challenge_id,
            challenge_hash=new_challenge_hash,
            readback_text=new_readback,
            expires_at=new_expires_at,
            status="pending",
            created_at=now_iso,
        )
        raw_inc = incident.model_dump(mode="python")
        raw_inc.update(
            {
                "status": IncidentStatus.AWAITING_APPROVAL,
                "severity": Severity(new_payload.get("severity", incident.severity)),
                "owner_team": new_payload.get("owner_team", incident.owner_team),
                "owner_assignee": new_payload.get("assignee", incident.owner_assignee),
                "updated_at": now_iso,
            }
        )
        next_inc = IncidentRecord.model_validate(raw_inc)
        return old_edited, new_proposal, None, next_inc

    # decision.decision == "approve"
    validate_confirmation_phrase(decision.confirmation_phrase)
    approved = proposal.model_copy(update={"status": "approved"})
    effects_list = proposal.canonical_payload.get("effects")
    if isinstance(effects_list, list) and effects_list:
        effects_map = {str(k): EffectStatus.PENDING for k in effects_list}
    else:
        effects_map = effects_for_action_kind(proposal.action_kind)

    approval_id = f"APR-{proposal.proposal_id}-r{proposal.action_revision}"
    request_marker = f"cc-op-{proposal.incident_id}-{proposal.proposal_id}-r{proposal.action_revision}"
    operation = OperationRecord(
        operation_id=f"OP-{uuid.uuid4().hex[:10]}",
        proposal_id=proposal.proposal_id,
        incident_id=proposal.incident_id,
        tenant_id=proposal.tenant_id,
        approval_id=approval_id,
        request_marker=request_marker,
        status=OperationStatus.RESERVED,
        attempts=0,
        effects=effects_map,
        receipts=[],
        created_at=now_iso,
        updated_at=now_iso,
    )
    next_inc = incident.model_copy(
        update={
            "status": IncidentStatus.EXECUTING,
            "revision": incident.revision + 1,
            "updated_at": now_iso,
        }
    )
    return approved, None, operation, next_inc


def _verify_audit_entries(entries: list[dict[str, Any]]) -> dict[str, Any]:
    """Verify hash-chained tamper-evident integrity across ordered audit entries."""
    if not entries:
        return {"valid": True, "entries_checked": 0, "first_broken_seq": None}
    prev_hash = "0" * 64
    for entry in entries:
        body = {
            "seq": entry["seq"],
            "ts": entry["ts"],
            "tenant_id": entry["tenant_id"],
            "incident_id": entry["incident_id"],
            "step": entry["step"],
            "payload": entry["payload"],
        }
        expected = hashlib.sha256((prev_hash + canonical_json_dumps(body)).encode("utf-8")).hexdigest()
        if entry.get("prev_hash") != prev_hash or entry.get("hash") != expected:
            return {"valid": False, "entries_checked": entry["seq"], "first_broken_seq": entry["seq"]}
        prev_hash = entry["hash"]
    return {"valid": True, "entries_checked": len(entries), "first_broken_seq": None}


class SQLiteStateStore(StateStore):
    """Durable local SQLite StateStore with WAL mode, FK/UNIQUE constraints, and CAS."""

    def __init__(self, db_path: Optional[str | Path] = None) -> None:
        resolved = Path(db_path or os.getenv("CAUSECALL_SQLITE_PATH", "data/causecall.db"))
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self._db_path = resolved
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self._db_path),
            timeout=30.0,
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    @property
    def backend_name(self) -> str:
        return "sqlite"

    @property
    def ready(self) -> bool:
        try:
            with self._lock:
                self._conn.execute("SELECT 1").fetchone()
            return True
        except Exception:
            return False

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._conn.execute("PRAGMA busy_timeout=15000;")
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS sessions (
                    session_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    role TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    json_data TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS incidents (
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    status TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    updated_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, incident_id)
                );
                CREATE INDEX IF NOT EXISTS idx_incidents_trace
                    ON incidents (tenant_id, trace_id);
                CREATE INDEX IF NOT EXISTS idx_incidents_sig
                    ON incidents (tenant_id, signature);

                CREATE TABLE IF NOT EXISTS events (
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    event_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    event_type TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, incident_id, seq),
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS artifacts (
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    artifact_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, incident_id, artifact_id),
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS proposals (
                    tenant_id TEXT NOT NULL,
                    proposal_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    incident_revision INTEGER NOT NULL,
                    action_revision INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    challenge_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, proposal_id),
                    UNIQUE (tenant_id, challenge_id),
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS operations (
                    tenant_id TEXT NOT NULL,
                    operation_id TEXT NOT NULL,
                    proposal_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    approval_id TEXT NOT NULL,
                    request_marker TEXT NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, operation_id),
                    UNIQUE (tenant_id, approval_id),
                    UNIQUE (tenant_id, request_marker),
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS verifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    trace_id TEXT NOT NULL,
                    verified_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS audit_entries (
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    seq INTEGER NOT NULL,
                    entry_hash TEXT NOT NULL,
                    prev_hash TEXT NOT NULL,
                    ts TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, seq)
                );

                CREATE TABLE IF NOT EXISTS knowledge_summaries (
                    tenant_id TEXT NOT NULL,
                    summary_id TEXT NOT NULL,
                    signature TEXT NOT NULL,
                    source_revision TEXT NOT NULL,
                    verified_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, summary_id)
                );

                CREATE TABLE IF NOT EXISTS daily_session_counts (
                    day_utc TEXT PRIMARY KEY,
                    session_count INTEGER NOT NULL DEFAULT 0,
                    voice_seconds_used INTEGER NOT NULL DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS runtime_config (
                    config_id TEXT PRIMARY KEY,
                    json_data TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS voice_leases (
                    session_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL,
                    acquired_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS workflow_checkpoints (
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    checkpoint_id TEXT NOT NULL,
                    turn_id TEXT,
                    step_name TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, incident_id),
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS attachments (
                    tenant_id TEXT NOT NULL,
                    incident_id TEXT NOT NULL,
                    attachment_id TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    mime_type TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    gcs_uri TEXT,
                    created_at TEXT NOT NULL,
                    json_data TEXT NOT NULL,
                    PRIMARY KEY (tenant_id, incident_id, attachment_id),
                    FOREIGN KEY (tenant_id, incident_id)
                        REFERENCES incidents(tenant_id, incident_id) ON DELETE CASCADE
                );
                """
            )
            cols = {
                r["name"]
                for r in self._conn.execute("PRAGMA table_info(daily_session_counts)").fetchall()
            }
            if "voice_seconds_used" not in cols:
                self._conn.execute(
                    "ALTER TABLE daily_session_counts ADD COLUMN voice_seconds_used INTEGER NOT NULL DEFAULT 0"
                )

    def _begin_immediate(self) -> None:
        self._conn.execute("BEGIN IMMEDIATE")

    def _get_runtime_quota_config_unlocked(self) -> RuntimeQuotaConfig:
        row = self._conn.execute(
            "SELECT json_data FROM runtime_config WHERE config_id = 'runtime_quotas'"
        ).fetchone()
        if row is None:
            return RuntimeQuotaConfig.from_env()
        try:
            return RuntimeQuotaConfig.model_validate_json(row["json_data"])
        except Exception:
            return RuntimeQuotaConfig.from_env()

    def get_runtime_quota_config(self) -> RuntimeQuotaConfig:
        with self._lock:
            return self._get_runtime_quota_config_unlocked()

    def update_runtime_quota_config(
        self,
        update: RuntimeQuotaUpdateRequest,
        *,
        updated_by: str = "admin",
    ) -> RuntimeQuotaConfig:
        now_iso = _utc_now_iso()
        with self._lock:
            self._begin_immediate()
            try:
                current = self._get_runtime_quota_config_unlocked()
                patch = update.model_dump(exclude_none=True)
                patch["updated_at"] = now_iso
                patch["updated_by"] = updated_by
                merged = current.model_copy(update=patch)
                validated = RuntimeQuotaConfig.model_validate(merged.model_dump())
                self._conn.execute(
                    "INSERT OR REPLACE INTO runtime_config (config_id, json_data) VALUES ('runtime_quotas', ?)",
                    (validated.model_dump_json(),),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise
        self.append_audit_entry(
            "system-admin",
            "runtime_quotas",
            "runtime_quota_updated",
            validated.model_dump(mode="json"),
        )
        return validated

    def get_daily_usage(self, day_utc: Optional[str] = None) -> dict[str, Any]:
        key = day_utc or _utc_day_key()
        with self._lock:
            row = self._conn.execute(
                "SELECT day_utc, session_count, voice_seconds_used FROM daily_session_counts WHERE day_utc = ?",
                (key,),
            ).fetchone()
        if row is None:
            return {"day_utc": key, "session_count": 0, "voice_seconds_used": 0}
        return {
            "day_utc": row["day_utc"],
            "session_count": int(row["session_count"] or 0),
            "voice_seconds_used": int(row["voice_seconds_used"] or 0),
        }

    def acquire_voice_lease(self, session_id: str, *, tenant_id: str = "", ttl_seconds: int = 30) -> dict[str, Any]:
        now_dt = _utc_now()
        now_iso = now_dt.isoformat().replace("+00:00", "Z")
        exp_iso = (now_dt + timedelta(seconds=max(5, ttl_seconds))).isoformat().replace("+00:00", "Z")
        day_key = _utc_day_key(now_iso)
        with self._lock:
            self._begin_immediate()
            try:
                cfg = self._get_runtime_quota_config_unlocked()
                if cfg.emergency_shutdown:
                    raise StoreQuotaError("Service temporarily paused by administrator kill switch.")
                if not cfg.voice_enabled:
                    raise StoreQuotaError("Voice mode is temporarily disabled by administrator.")
                day_row = self._conn.execute(
                    "SELECT voice_seconds_used FROM daily_session_counts WHERE day_utc = ?",
                    (day_key,),
                ).fetchone()
                daily_voice = int(day_row["voice_seconds_used"] or 0) if day_row is not None else 0
                if daily_voice >= cfg.daily_voice_seconds_limit:
                    raise StoreQuotaError("Aggregate daily voice quota exhausted.")
                rows = self._conn.execute("SELECT session_id, expires_at FROM voice_leases").fetchall()
                active = 0
                for r in rows:
                    sid = str(r["session_id"])
                    if _is_expired(str(r["expires_at"]), now_iso):
                        self._conn.execute("DELETE FROM voice_leases WHERE session_id = ?", (sid,))
                        continue
                    if sid == session_id:
                        raise StoreQuotaError("Voice session is already connected on another socket.")
                    active += 1
                if active >= cfg.concurrent_voice_sessions_limit:
                    raise StoreQuotaError(
                        f"Concurrent voice connection limit ({cfg.concurrent_voice_sessions_limit}) reached; please retry shortly."
                    )
                self._conn.execute(
                    "INSERT OR REPLACE INTO voice_leases (session_id, tenant_id, acquired_at, expires_at) VALUES (?, ?, ?, ?)",
                    (session_id, tenant_id, now_iso, exp_iso),
                )
                self._conn.execute("COMMIT")
                return {"session_id": session_id, "active_count": active + 1, "expires_at": exp_iso}
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def renew_voice_lease(self, session_id: str, *, ttl_seconds: int = 30) -> None:
        exp_iso = (_utc_now() + timedelta(seconds=max(5, ttl_seconds))).isoformat().replace("+00:00", "Z")
        with self._lock:
            self._begin_immediate()
            try:
                self._conn.execute(
                    "UPDATE voice_leases SET expires_at = ? WHERE session_id = ?",
                    (exp_iso, session_id),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def release_voice_lease(self, session_id: str) -> None:
        with self._lock:
            self._begin_immediate()
            try:
                self._conn.execute("DELETE FROM voice_leases WHERE session_id = ?", (session_id,))
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def count_active_voice_leases(self) -> int:
        now_iso = _utc_now_iso()
        with self._lock:
            rows = self._conn.execute("SELECT expires_at FROM voice_leases").fetchall()
        return sum(1 for r in rows if not _is_expired(str(r["expires_at"]), now_iso))

    def create_session(self, session: DemoSessionInfo) -> DemoSessionInfo:
        now_iso = _utc_now_iso()
        day_key = _utc_day_key(now_iso)
        with self._lock:
            self._begin_immediate()
            try:
                cfg = self._get_runtime_quota_config_unlocked()
                if cfg.emergency_shutdown:
                    raise StoreQuotaError("Service temporarily paused by administrator kill switch.")
                max_concurrent = cfg.concurrent_sessions_limit
                max_daily = cfg.daily_visitor_sessions_limit
                existing = self._conn.execute(
                    "SELECT 1 FROM sessions WHERE session_id = ?",
                    (session.session_id,),
                ).fetchone()
                if existing is None:
                    rows = self._conn.execute("SELECT session_id, json_data FROM sessions").fetchall()
                    active_count = 0
                    for r in rows:
                        try:
                            s_obj = DemoSessionInfo.model_validate_json(r["json_data"])
                        except Exception:
                            continue
                        if _session_is_active(s_obj, now_iso):
                            active_count += 1
                    if active_count >= max_concurrent:
                        raise StoreQuotaError(
                            f"Concurrent active session limit ({max_concurrent}) reached; please retry shortly."
                        )
                    day_row = self._conn.execute(
                        "SELECT session_count, voice_seconds_used FROM daily_session_counts WHERE day_utc = ?",
                        (day_key,),
                    ).fetchone()
                    daily_count = int(day_row["session_count"]) if day_row is not None else 0
                    if daily_count >= max_daily:
                        raise StoreQuotaError(f"Daily session limit ({max_daily}) reached.")
                    self._conn.execute(
                        """
                        INSERT INTO daily_session_counts (day_utc, session_count, voice_seconds_used)
                        VALUES (?, 1, 0)
                        ON CONFLICT(day_utc) DO UPDATE SET session_count = session_count + 1
                        """,
                        (day_key,),
                    )

                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO sessions
                        (session_id, tenant_id, actor_id, role, expires_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        session.session_id,
                        session.tenant_id,
                        session.actor_id,
                        session.role,
                        session.expires_at,
                        session.model_dump_json(),
                    ),
                )
                self._conn.execute("COMMIT")
                return session
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_session(self, session_id: str) -> Optional[DemoSessionInfo]:
        with self._lock:
            row = self._conn.execute(
                "SELECT json_data FROM sessions WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        if row is None:
            return None
        return DemoSessionInfo.model_validate_json(row["json_data"])

    def touch_session(self, session_id: str, idle_expires_at: str) -> Optional[DemoSessionInfo]:
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT json_data FROM sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if row is None:
                    self._conn.execute("COMMIT")
                    return None
                session = DemoSessionInfo.model_validate_json(row["json_data"])
                updated = session.model_copy(update={"idle_expires_at": idle_expires_at})
                self._conn.execute(
                    "UPDATE sessions SET json_data = ? WHERE session_id = ?",
                    (updated.model_dump_json(), session_id),
                )
                self._conn.execute("COMMIT")
                return updated
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def consume_session_quota(
        self,
        session_id: str,
        *,
        turns: int = 0,
        voice_seconds: int = 0,
        tool_calls: int = 0,
        argon_calls: int = 0,
        reasoning_calls: int = 0,
        for_verification: bool = False,
    ) -> DemoSessionInfo:
        day_key = _utc_day_key()
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT json_data FROM sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if row is None:
                    raise StoreNotFoundError(f"Session {session_id} not found")
                session = DemoSessionInfo.model_validate_json(row["json_data"])
                cfg = self._get_runtime_quota_config_unlocked()
                day_row = self._conn.execute(
                    "SELECT session_count, voice_seconds_used FROM daily_session_counts WHERE day_utc = ?",
                    (day_key,),
                ).fetchone()
                daily_voice = int(day_row["voice_seconds_used"] or 0) if day_row is not None else 0
                updated = _apply_session_quota_delta(
                    session,
                    turns=turns,
                    voice_seconds=voice_seconds,
                    tool_calls=tool_calls,
                    argon_calls=argon_calls,
                    reasoning_calls=reasoning_calls,
                    for_verification=for_verification,
                    config=cfg,
                    daily_voice_seconds_used=daily_voice,
                )
                self._conn.execute(
                    "UPDATE sessions SET json_data = ? WHERE session_id = ?",
                    (updated.model_dump_json(), session_id),
                )
                if voice_seconds > 0:
                    self._conn.execute(
                        """
                        INSERT INTO daily_session_counts (day_utc, session_count, voice_seconds_used)
                        VALUES (?, 0, ?)
                        ON CONFLICT(day_utc) DO UPDATE SET voice_seconds_used = COALESCE(voice_seconds_used, 0) + ?
                        """,
                        (day_key, voice_seconds, voice_seconds),
                    )
                self._conn.execute("COMMIT")
                return updated
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def create_incident(self, incident: IncidentRecord) -> IncidentRecord:
        with self._lock:
            self._begin_immediate()
            try:
                self._conn.execute(
                    """
                    INSERT INTO incidents
                        (tenant_id, incident_id, trace_id, signature, status, revision, updated_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        incident.tenant_id,
                        incident.incident_id,
                        incident.trace_id,
                        incident.signature,
                        incident.status.value,
                        incident.revision,
                        incident.updated_at,
                        incident.model_dump_json(),
                    ),
                )
                self._conn.execute("COMMIT")
                return incident
            except sqlite3.IntegrityError as exc:
                self._conn.execute("ROLLBACK")
                raise StoreConflictError(f"Incident {incident.incident_id} already exists") from exc
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_incident(self, tenant_id: str, incident_id: str) -> Optional[IncidentRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT json_data FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                (tenant_id, incident_id),
            ).fetchone()
        if row is None:
            return None
        return IncidentRecord.model_validate_json(row["json_data"])

    def list_incidents(self, tenant_id: str, *, status: Optional[str] = None, limit: int = 50) -> list[IncidentRecord]:
        capped = max(1, min(limit, 200))
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT json_data FROM incidents WHERE tenant_id = ? AND status = ? ORDER BY updated_at DESC LIMIT ?",
                    (tenant_id, status, capped),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT json_data FROM incidents WHERE tenant_id = ? ORDER BY updated_at DESC LIMIT ?",
                    (tenant_id, capped),
                ).fetchall()
        return [IncidentRecord.model_validate_json(r["json_data"]) for r in rows]

    def find_incident_by_trace_or_signature(self, tenant_id: str, trace_id: str, signature: str) -> Optional[IncidentRecord]:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT json_data FROM incidents
                WHERE tenant_id = ? AND trace_id = ? AND status != 'RESOLVED'
                ORDER BY updated_at DESC LIMIT 1
                """,
                (tenant_id, trace_id),
            ).fetchone()
            if row is None and signature:
                row = self._conn.execute(
                    """
                    SELECT json_data FROM incidents
                    WHERE tenant_id = ? AND signature = ? AND status != 'RESOLVED'
                    ORDER BY updated_at DESC LIMIT 1
                    """,
                    (tenant_id, signature),
                ).fetchone()
        if row is None:
            return None
        return IncidentRecord.model_validate_json(row["json_data"])

    def update_incident_cas(
        self,
        tenant_id: str,
        incident_id: str,
        expected_revision: int,
        updates: dict[str, Any],
    ) -> IncidentRecord:
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT json_data FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if row is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                current = IncidentRecord.model_validate_json(row["json_data"])
                if current.revision != expected_revision:
                    raise StoreConflictError(
                        f"CAS conflict on incident {incident_id}: expected revision {expected_revision}, got {current.revision}"
                    )
                merged = current.model_dump(mode="python")
                merged.update(updates)
                merged["revision"] = expected_revision + 1
                merged.setdefault("updated_at", _utc_now_iso())
                updated = IncidentRecord.model_validate(merged)
                cur = self._conn.execute(
                    """
                    UPDATE incidents
                    SET trace_id = ?, signature = ?, status = ?, revision = ?, updated_at = ?, json_data = ?
                    WHERE tenant_id = ? AND incident_id = ? AND revision = ?
                    """,
                    (
                        updated.trace_id,
                        updated.signature,
                        updated.status.value,
                        updated.revision,
                        updated.updated_at,
                        updated.model_dump_json(),
                        tenant_id,
                        incident_id,
                        expected_revision,
                    ),
                )
                if cur.rowcount != 1:
                    raise StoreConflictError(f"CAS update race on incident {incident_id}")
                self._conn.execute("COMMIT")
                return updated
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def append_event(
        self,
        tenant_id: str,
        incident_id: str,
        event_type: str,
        revision: int,
        payload: dict[str, Any],
        turn_id: Optional[str] = None,
    ) -> CanonicalEventEnvelope:
        with self._lock:
            self._begin_immediate()
            try:
                inc_exists = self._conn.execute(
                    "SELECT 1 FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if inc_exists is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                row = self._conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) AS max_seq FROM events WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                next_seq = int(row["max_seq"]) + 1
                envelope = CanonicalEventEnvelope(
                    schema_version=1,
                    event_id=f"evt-{uuid.uuid4().hex[:12]}",
                    seq=next_seq,
                    incident_id=incident_id,
                    turn_id=turn_id,
                    revision=revision,
                    ts=_utc_now_iso(),
                    type=EventType(event_type),
                    payload=payload,
                )
                self._conn.execute(
                    """
                    INSERT INTO events
                        (tenant_id, incident_id, seq, event_id, revision, event_type, ts, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        incident_id,
                        envelope.seq,
                        envelope.event_id,
                        envelope.revision,
                        envelope.type.value,
                        envelope.ts,
                        envelope.model_dump_json(),
                    ),
                )
                self._conn.execute("COMMIT")
                return envelope
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_events(self, tenant_id: str, incident_id: str, *, after_seq: int = 0) -> list[CanonicalEventEnvelope]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT json_data FROM events
                WHERE tenant_id = ? AND incident_id = ? AND seq > ?
                ORDER BY seq ASC
                """,
                (tenant_id, incident_id, max(0, after_seq)),
            ).fetchall()
        return [CanonicalEventEnvelope.model_validate_json(r["json_data"]) for r in rows]

    def save_artifacts(self, tenant_id: str, incident_id: str, artifacts: list[TypedArtifact]) -> None:
        if not artifacts:
            return
        with self._lock:
            self._begin_immediate()
            try:
                inc_exists = self._conn.execute(
                    "SELECT 1 FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if inc_exists is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                for art in artifacts:
                    self._conn.execute(
                        """
                        INSERT OR REPLACE INTO artifacts
                            (tenant_id, incident_id, artifact_id, revision, created_at, json_data)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tenant_id,
                            incident_id,
                            art.artifact_id,
                            art.revision,
                            art.created_at,
                            art.model_dump_json(),
                        ),
                    )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_artifacts(self, tenant_id: str, incident_id: str) -> list[TypedArtifact]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT json_data FROM artifacts
                WHERE tenant_id = ? AND incident_id = ?
                ORDER BY revision ASC, created_at ASC
                """,
                (tenant_id, incident_id),
            ).fetchall()
        return [TypedArtifact.model_validate_json(r["json_data"]) for r in rows]

    def create_proposal(self, proposal: ProposalRecord) -> ProposalRecord:
        with self._lock:
            self._begin_immediate()
            try:
                self._conn.execute(
                    """
                    INSERT INTO proposals
                        (tenant_id, proposal_id, incident_id, incident_revision, action_revision,
                         status, challenge_id, expires_at, created_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        proposal.tenant_id,
                        proposal.proposal_id,
                        proposal.incident_id,
                        proposal.incident_revision,
                        proposal.action_revision,
                        proposal.status,
                        proposal.challenge_id,
                        proposal.expires_at,
                        proposal.created_at,
                        proposal.model_dump_json(),
                    ),
                )
                self._conn.execute("COMMIT")
                return proposal
            except sqlite3.IntegrityError as exc:
                self._conn.execute("ROLLBACK")
                raise StoreConflictError(f"Duplicate proposal or challenge_id: {proposal.proposal_id}") from exc
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def create_proposal_cas(
        self,
        *,
        tenant_id: str,
        incident_id: str,
        expected_revision: int,
        incident_updates: dict[str, Any],
        proposal_builder: Callable[[IncidentRecord, int], tuple[ProposalRecord, list[TypedArtifact]]],
        supersede_reason: str = "replaced_by_new_proposal",
    ) -> tuple[IncidentRecord, ProposalRecord, int]:
        """Atomically supersede prior pending proposals, update incident CAS, compute action_revision, and persist proposal."""
        with self._lock:
            self._begin_immediate()
            try:
                inc_row = self._conn.execute(
                    "SELECT json_data FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if inc_row is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                incident = IncidentRecord.model_validate_json(inc_row["json_data"])
                if incident.revision != expected_revision:
                    raise StoreConflictError(
                        f"Incident revision mismatch: expected {expected_revision}, actual {incident.revision}"
                    )

                all_props = self._conn.execute(
                    "SELECT action_revision, status, json_data FROM proposals WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchall()
                max_action_rev = max((int(r["action_revision"]) for r in all_props), default=0)

                superseded_count = 0
                for row in all_props:
                    if row["status"] == "pending":
                        prop = ProposalRecord.model_validate_json(row["json_data"])
                        updated = prop.model_copy(
                            update={
                                "status": "superseded",
                                "superseded_by": f"invalidated:{supersede_reason[:64]}",
                            }
                        )
                        cur = self._conn.execute(
                            "UPDATE proposals SET status = 'superseded', json_data = ? WHERE tenant_id = ? AND proposal_id = ? AND status = 'pending'",
                            (updated.model_dump_json(), tenant_id, prop.proposal_id),
                        )
                        superseded_count += cur.rowcount

                now_iso = _utc_now_iso()
                next_rev = incident.revision + 1
                clean_updates = {k: v for k, v in incident_updates.items() if k != "revision"}
                updated_inc = IncidentRecord.model_validate(
                    {**incident.model_dump(), **clean_updates, "revision": next_rev, "updated_at": now_iso}
                )
                proposal, artifacts = proposal_builder(updated_inc, max_action_rev + 1)

                cur = self._conn.execute(
                    """
                    UPDATE incidents
                    SET trace_id = ?, signature = ?, status = ?, revision = ?, updated_at = ?, json_data = ?
                    WHERE tenant_id = ? AND incident_id = ? AND revision = ?
                    """,
                    (
                        updated_inc.trace_id,
                        updated_inc.signature,
                        updated_inc.status.value,
                        updated_inc.revision,
                        updated_inc.updated_at,
                        updated_inc.model_dump_json(),
                        tenant_id,
                        incident_id,
                        expected_revision,
                    ),
                )
                if cur.rowcount != 1:
                    raise StoreConflictError(f"CAS update race on incident {incident_id}")
                self._conn.execute(
                    """
                    INSERT INTO proposals
                        (tenant_id, proposal_id, incident_id, incident_revision, action_revision,
                         status, challenge_id, expires_at, created_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        proposal.tenant_id,
                        proposal.proposal_id,
                        proposal.incident_id,
                        proposal.incident_revision,
                        proposal.action_revision,
                        proposal.status,
                        proposal.challenge_id,
                        proposal.expires_at,
                        proposal.created_at,
                        proposal.model_dump_json(),
                    ),
                )
                for art in artifacts:
                    self._conn.execute(
                        """
                        INSERT OR REPLACE INTO artifacts
                            (tenant_id, incident_id, artifact_id, revision, created_at, json_data)
                        VALUES (?, ?, ?, ?, ?, ?)
                        """,
                        (
                            tenant_id,
                            incident_id,
                            art.artifact_id,
                            art.revision,
                            art.created_at,
                            art.model_dump_json(),
                        ),
                    )
                self._conn.execute("COMMIT")
                return updated_inc, proposal, superseded_count
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def get_proposal(self, tenant_id: str, proposal_id: str) -> Optional[ProposalRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT json_data FROM proposals WHERE tenant_id = ? AND proposal_id = ?",
                (tenant_id, proposal_id),
            ).fetchone()
        if row is None:
            return None
        prop = ProposalRecord.model_validate_json(row["json_data"])
        if prop.status == "pending" and _is_expired(prop.expires_at):
            return prop.model_copy(update={"status": "expired"})
        return prop

    def list_proposals(self, tenant_id: str, incident_id: str) -> list[ProposalRecord]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT json_data FROM proposals
                WHERE tenant_id = ? AND incident_id = ?
                ORDER BY action_revision ASC, created_at ASC
                """,
                (tenant_id, incident_id),
            ).fetchall()
        out: list[ProposalRecord] = []
        for r in rows:
            prop = ProposalRecord.model_validate_json(r["json_data"])
            if prop.status == "pending" and _is_expired(prop.expires_at):
                prop = prop.model_copy(update={"status": "expired"})
            out.append(prop)
        return out

    def supersede_pending_proposals(
        self,
        tenant_id: str,
        incident_id: str,
        reason: str,
        superseded_by: Optional[str] = None,
    ) -> int:
        with self._lock:
            self._begin_immediate()
            try:
                rows = self._conn.execute(
                    """
                    SELECT proposal_id, json_data FROM proposals
                    WHERE tenant_id = ? AND incident_id = ? AND status = 'pending'
                    """,
                    (tenant_id, incident_id),
                ).fetchall()
                count = 0
                for row in rows:
                    prop = ProposalRecord.model_validate_json(row["json_data"])
                    updated = prop.model_copy(
                        update={
                            "status": "superseded",
                            "superseded_by": superseded_by or f"invalidated:{reason[:64]}",
                        }
                    )
                    cur = self._conn.execute(
                        """
                        UPDATE proposals SET status = 'superseded', json_data = ?
                        WHERE tenant_id = ? AND proposal_id = ? AND status = 'pending'
                        """,
                        (updated.model_dump_json(), tenant_id, prop.proposal_id),
                    )
                    count += cur.rowcount
                self._conn.execute("COMMIT")
                return count
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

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
        with self._lock:
            self._begin_immediate()
            try:
                p_row = self._conn.execute(
                    "SELECT json_data FROM proposals WHERE tenant_id = ? AND proposal_id = ?",
                    (tenant_id, proposal_id),
                ).fetchone()
                if p_row is None:
                    raise StoreNotFoundError(f"Proposal {proposal_id} not found")
                proposal = ProposalRecord.model_validate_json(p_row["json_data"])

                i_row = self._conn.execute(
                    "SELECT json_data FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, proposal.incident_id),
                ).fetchone()
                if i_row is None:
                    raise StoreNotFoundError(f"Incident {proposal.incident_id} not found")
                incident = IncidentRecord.model_validate_json(i_row["json_data"])

                if proposal.status == "pending" and _is_expired(proposal.expires_at, now_iso):
                    expired = proposal.model_copy(update={"status": "expired"})
                    self._conn.execute(
                        "UPDATE proposals SET status = 'expired', json_data = ? WHERE tenant_id = ? AND proposal_id = ? AND status = 'pending'",
                        (expired.model_dump_json(), tenant_id, proposal_id),
                    )
                    self._conn.execute("COMMIT")
                    raise StoreConflictError(f"Proposal {proposal_id} has expired")

                old_updated, new_prop, operation, next_incident = _prepare_proposal_decision(
                    proposal=proposal,
                    incident=incident,
                    actor_id=actor_id,
                    session_id=session_id,
                    decision=decision,
                    now_iso=now_iso,
                )

                cur = self._conn.execute(
                    """
                    UPDATE proposals SET status = ?, json_data = ?
                    WHERE tenant_id = ? AND proposal_id = ? AND status = 'pending'
                    """,
                    (old_updated.status, old_updated.model_dump_json(), tenant_id, proposal_id),
                )
                if cur.rowcount != 1:
                    raise StoreConflictError(f"Concurrent modification on proposal {proposal_id}")

                if new_prop is not None:
                    self._conn.execute(
                        """
                        INSERT INTO proposals
                            (tenant_id, proposal_id, incident_id, incident_revision, action_revision,
                             status, challenge_id, expires_at, created_at, json_data)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_prop.tenant_id,
                            new_prop.proposal_id,
                            new_prop.incident_id,
                            new_prop.incident_revision,
                            new_prop.action_revision,
                            new_prop.status,
                            new_prop.challenge_id,
                            new_prop.expires_at,
                            new_prop.created_at,
                            new_prop.model_dump_json(),
                        ),
                    )

                if operation is not None:
                    self._conn.execute(
                        """
                        INSERT INTO operations
                            (tenant_id, operation_id, proposal_id, incident_id, approval_id,
                             request_marker, status, updated_at, json_data)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            operation.tenant_id,
                            operation.operation_id,
                            operation.proposal_id,
                            operation.incident_id,
                            operation.approval_id,
                            operation.request_marker,
                            operation.status.value,
                            operation.updated_at,
                            operation.model_dump_json(),
                        ),
                    )

                inc_cur = self._conn.execute(
                    """
                    UPDATE incidents SET status = ?, revision = ?, updated_at = ?, json_data = ?
                    WHERE tenant_id = ? AND incident_id = ? AND revision = ?
                    """,
                    (
                        next_incident.status.value,
                        next_incident.revision,
                        next_incident.updated_at,
                        next_incident.model_dump_json(),
                        tenant_id,
                        incident.incident_id,
                        incident.revision,
                    ),
                )
                if inc_cur.rowcount != 1:
                    raise StoreConflictError("Concurrent modification on incident during decision")

                self._conn.execute("COMMIT")
                return (new_prop if new_prop is not None else old_updated), operation
            except StoreConflictError:
                # If we already committed the expired marker above, rollback is harmless
                try:
                    if self._conn.in_transaction:
                        self._conn.execute("ROLLBACK")
                except Exception:
                    pass
                raise
            except sqlite3.IntegrityError as exc:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise StoreConflictError("Duplicate approval_id or request_marker blocked") from exc
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def get_operation(self, tenant_id: str, operation_id: str) -> Optional[OperationRecord]:
        with self._lock:
            row = self._conn.execute(
                "SELECT json_data FROM operations WHERE tenant_id = ? AND operation_id = ?",
                (tenant_id, operation_id),
            ).fetchone()
        if row is None:
            return None
        return OperationRecord.model_validate_json(row["json_data"])

    def list_operations(self, tenant_id: str, incident_id: str) -> list[OperationRecord]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT json_data FROM operations
                WHERE tenant_id = ? AND incident_id = ?
                ORDER BY updated_at ASC
                """,
                (tenant_id, incident_id),
            ).fetchall()
        return [OperationRecord.model_validate_json(r["json_data"]) for r in rows]

    def update_operation(self, tenant_id: str, operation: OperationRecord) -> OperationRecord:
        if operation.tenant_id != tenant_id:
            raise StoreForbiddenError("Operation tenant mismatch")
        with self._lock:
            self._begin_immediate()
            try:
                cur = self._conn.execute(
                    """
                    UPDATE operations
                    SET status = ?, updated_at = ?, json_data = ?
                    WHERE tenant_id = ? AND operation_id = ?
                    """,
                    (
                        operation.status.value,
                        operation.updated_at,
                        operation.model_dump_json(),
                        tenant_id,
                        operation.operation_id,
                    ),
                )
                if cur.rowcount != 1:
                    raise StoreNotFoundError(f"Operation {operation.operation_id} not found")
                self._conn.execute("COMMIT")
                return operation
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def claim_operation_effect_cas(
        self,
        tenant_id: str,
        operation_id: str,
        effect_key: str,
        *,
        allowed_statuses: tuple[EffectStatus, ...] = (EffectStatus.PENDING,),
    ) -> Optional[OperationRecord]:
        """Atomically transition one effect to IN_FLIGHT; return updated op or None if already claimed/done."""
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT json_data FROM operations WHERE tenant_id = ? AND operation_id = ?",
                    (tenant_id, operation_id),
                ).fetchone()
                if row is None:
                    raise StoreNotFoundError(f"Operation {operation_id} not found")
                op = OperationRecord.model_validate_json(row["json_data"])
                cur_status = op.effects.get(effect_key)
                if cur_status not in allowed_statuses:
                    self._conn.execute("COMMIT")
                    return None
                effects = dict(op.effects)
                effects[effect_key] = EffectStatus.IN_FLIGHT
                updated = op.model_copy(
                    update={
                        "status": OperationStatus.EXECUTING,
                        "attempts": op.attempts + 1,
                        "effects": effects,
                        "updated_at": _utc_now_iso(),
                    }
                )
                self._conn.execute(
                    "UPDATE operations SET status = ?, updated_at = ?, json_data = ? WHERE tenant_id = ? AND operation_id = ?",
                    (updated.status.value, updated.updated_at, updated.model_dump_json(), tenant_id, operation_id),
                )
                self._conn.execute("COMMIT")
                return updated
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def record_operation_effect_cas(
        self,
        tenant_id: str,
        operation_id: str,
        effect_key: str,
        *,
        new_status: EffectStatus,
        receipt: Any = None,
        last_error: Optional[str] = None,
    ) -> OperationRecord:
        """Atomically persist one effect result + receipt against latest OperationRecord without clobbering siblings."""
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT json_data FROM operations WHERE tenant_id = ? AND operation_id = ?",
                    (tenant_id, operation_id),
                ).fetchone()
                if row is None:
                    raise StoreNotFoundError(f"Operation {operation_id} not found")
                op = OperationRecord.model_validate_json(row["json_data"])
                effects = dict(op.effects)
                effects[effect_key] = new_status
                receipts = list(op.receipts)
                if receipt is not None:
                    receipts.append(receipt)
                statuses = set(effects.values())
                if statuses == {EffectStatus.VERIFIED}:
                    op_status = OperationStatus.COMPLETED
                elif EffectStatus.IN_FLIGHT in statuses:
                    op_status = OperationStatus.EXECUTING
                elif EffectStatus.VERIFIED in statuses:
                    op_status = OperationStatus.PARTIAL
                elif EffectStatus.UNKNOWN in statuses:
                    op_status = OperationStatus.UNKNOWN
                elif EffectStatus.PENDING in statuses:
                    op_status = OperationStatus.EXECUTING
                else:
                    op_status = OperationStatus.FAILED
                updated = op.model_copy(
                    update={
                        "status": op_status,
                        "effects": effects,
                        "receipts": receipts,
                        "last_error": last_error if last_error is not None else op.last_error,
                        "updated_at": _utc_now_iso(),
                    }
                )
                self._conn.execute(
                    "UPDATE operations SET status = ?, updated_at = ?, json_data = ? WHERE tenant_id = ? AND operation_id = ?",
                    (updated.status.value, updated.updated_at, updated.model_dump_json(), tenant_id, operation_id),
                )
                self._conn.execute("COMMIT")
                return updated
            except Exception:
                if self._conn.in_transaction:
                    self._conn.execute("ROLLBACK")
                raise

    def save_verification(self, tenant_id: str, incident_id: str, verification: SandboxRegressionResult) -> None:
        with self._lock:
            self._begin_immediate()
            try:
                inc_exists = self._conn.execute(
                    "SELECT 1 FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if inc_exists is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                self._conn.execute(
                    """
                    INSERT INTO verifications
                        (tenant_id, incident_id, trace_id, verified_at, json_data)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        incident_id,
                        verification.trace_id,
                        verification.verified_at,
                        verification.model_dump_json(),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_verifications(self, tenant_id: str, incident_id: str) -> list[SandboxRegressionResult]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT json_data FROM verifications
                WHERE tenant_id = ? AND incident_id = ?
                ORDER BY id ASC
                """,
                (tenant_id, incident_id),
            ).fetchall()
        return [SandboxRegressionResult.model_validate_json(r["json_data"]) for r in rows]

    # ------------------------------------------------------------------
    # Additional durable helpers: scoped hash-chained audit & knowledge
    # ------------------------------------------------------------------

    def append_audit_entry(self, tenant_id: str, incident_id: str, step: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._begin_immediate()
            try:
                row = self._conn.execute(
                    "SELECT seq, entry_hash FROM audit_entries WHERE tenant_id = ? ORDER BY seq DESC LIMIT 1",
                    (tenant_id,),
                ).fetchone()
                seq = (int(row["seq"]) + 1) if row is not None else 1
                prev_hash = str(row["entry_hash"]) if row is not None else ("0" * 64)
                ts = _utc_now_iso()
                body = {
                    "seq": seq,
                    "ts": ts,
                    "tenant_id": tenant_id,
                    "incident_id": incident_id,
                    "step": step,
                    "payload": payload,
                }
                entry_hash = hashlib.sha256((prev_hash + canonical_json_dumps(body)).encode("utf-8")).hexdigest()
                full_entry = {**body, "prev_hash": prev_hash, "hash": entry_hash}
                self._conn.execute(
                    """
                    INSERT INTO audit_entries
                        (tenant_id, incident_id, seq, entry_hash, prev_hash, ts, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (tenant_id, incident_id, seq, entry_hash, prev_hash, ts, json.dumps(full_entry)),
                )
                self._conn.execute("COMMIT")
                return full_entry
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_audit_entries(self, tenant_id: str, incident_id: Optional[str] = None) -> list[dict[str, Any]]:
        with self._lock:
            if incident_id:
                rows = self._conn.execute(
                    "SELECT json_data FROM audit_entries WHERE tenant_id = ? AND incident_id = ? ORDER BY seq ASC",
                    (tenant_id, incident_id),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT json_data FROM audit_entries WHERE tenant_id = ? ORDER BY seq ASC",
                    (tenant_id,),
                ).fetchall()
        return [json.loads(r["json_data"]) for r in rows]

    def verify_tenant_audit_chain(self, tenant_id: str) -> dict[str, Any]:
        return _verify_audit_entries(self.list_audit_entries(tenant_id))

    def save_knowledge_summary(self, tenant_id: str, summary: dict[str, Any]) -> None:
        with self._lock:
            self._begin_immediate()
            try:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO knowledge_summaries
                        (tenant_id, summary_id, signature, source_revision, verified_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        str(summary["summary_id"]),
                        str(summary.get("signature", "")),
                        str(summary.get("source_revision", "")),
                        str(summary.get("verified_at", _utc_now_iso())),
                        json.dumps(summary),
                    ),
                )
                self._conn.execute("COMMIT")
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def list_knowledge_summaries(self, tenant_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT json_data FROM knowledge_summaries WHERE tenant_id = ? ORDER BY verified_at DESC",
                (tenant_id,),
            ).fetchall()
        return [json.loads(r["json_data"]) for r in rows]

    def verify_tenant_audit_chain(self, tenant_id: str) -> dict[str, Any]:
        return _verify_audit_entries(self.list_audit_entries(tenant_id))

    def save_checkpoint(self, tenant_id: str, incident_id: str, checkpoint: dict[str, Any]) -> dict[str, Any]:
        now_iso = _utc_now_iso()
        cp = {
            **checkpoint,
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "checkpoint_id": str(checkpoint.get("checkpoint_id") or f"chk-{uuid.uuid4().hex[:10]}"),
            "updated_at": now_iso,
        }
        with self._lock:
            self._begin_immediate()
            try:
                inc_exists = self._conn.execute(
                    "SELECT 1 FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if inc_exists is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO workflow_checkpoints
                        (tenant_id, incident_id, checkpoint_id, turn_id, step_name, revision, status, updated_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        incident_id,
                        cp["checkpoint_id"],
                        cp.get("turn_id"),
                        str(cp.get("step_name") or "unknown"),
                        int(cp.get("revision") or 1),
                        str(cp.get("status") or "running"),
                        now_iso,
                        json.dumps(cp),
                    ),
                )
                self._conn.execute("COMMIT")
                return cp
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_checkpoint(self, tenant_id: str, incident_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT json_data FROM workflow_checkpoints WHERE tenant_id = ? AND incident_id = ?",
                (tenant_id, incident_id),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["json_data"])

    def save_attachment(
        self,
        tenant_id: str,
        incident_id: str,
        session_id: str,
        attachment: dict[str, Any],
    ) -> dict[str, Any]:
        size_bytes = int(attachment.get("size_bytes") or 0)
        if size_bytes > _max_attachment_bytes():
            raise StoreValidationError(f"Attachment exceeds per-file limit of {_max_attachment_bytes():,} bytes")
        max_files = _max_attachments_count()
        max_total = _max_total_attachment_bytes()
        with self._lock:
            self._begin_immediate()
            try:
                inc_exists = self._conn.execute(
                    "SELECT 1 FROM incidents WHERE tenant_id = ? AND incident_id = ?",
                    (tenant_id, incident_id),
                ).fetchone()
                if inc_exists is None:
                    raise StoreNotFoundError(f"Incident {incident_id} not found")
                s_row = self._conn.execute(
                    "SELECT json_data FROM sessions WHERE session_id = ?",
                    (session_id,),
                ).fetchone()
                if s_row is None:
                    raise StoreNotFoundError(f"Session {session_id} not found")
                session = DemoSessionInfo.model_validate_json(s_row["json_data"])
                if session.attachments_count + 1 > max_files:
                    raise StoreQuotaError(f"Session attachment count limit ({max_files} files) reached")
                if session.attachments_total_bytes + size_bytes > max_total:
                    raise StoreQuotaError(f"Session total attachment size limit ({max_total:,} bytes) reached")

                updated_sess = session.model_copy(
                    update={
                        "attachments_count": session.attachments_count + 1,
                        "attachments_total_bytes": session.attachments_total_bytes + size_bytes,
                    }
                )
                self._conn.execute(
                    "UPDATE sessions SET json_data = ? WHERE session_id = ?",
                    (updated_sess.model_dump_json(), session_id),
                )
                now_iso = str(attachment.get("created_at") or _utc_now_iso())
                att_id = str(attachment.get("attachment_id") or f"att-{uuid.uuid4().hex[:10]}")
                rec = {**attachment, "attachment_id": att_id, "tenant_id": tenant_id, "incident_id": incident_id, "created_at": now_iso}
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO attachments
                        (tenant_id, incident_id, attachment_id, filename, mime_type, size_bytes, sha256, gcs_uri, created_at, json_data)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        tenant_id,
                        incident_id,
                        att_id,
                        str(rec.get("filename") or "attachment.txt"),
                        str(rec.get("mime_type") or "application/octet-stream"),
                        size_bytes,
                        str(rec.get("sha256") or ""),
                        rec.get("gcs_uri"),
                        now_iso,
                        json.dumps(rec),
                    ),
                )
                self._conn.execute("COMMIT")
                return rec
            except Exception:
                self._conn.execute("ROLLBACK")
                raise

    def get_attachment(self, tenant_id: str, incident_id: str, attachment_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT json_data FROM attachments WHERE tenant_id = ? AND incident_id = ? AND attachment_id = ?",
                (tenant_id, incident_id, attachment_id),
            ).fetchone()
        if row is None:
            return None
        return json.loads(row["json_data"])

    def list_attachments(self, tenant_id: str, incident_id: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT json_data FROM attachments WHERE tenant_id = ? AND incident_id = ? ORDER BY created_at ASC",
                (tenant_id, incident_id),
            ).fetchall()
        return [json.loads(r["json_data"]) for r in rows]

    def verify_tenant_audit_chain(self, tenant_id: str) -> dict[str, Any]:
        return _verify_audit_entries(self.list_audit_entries(tenant_id))


class FirestoreStateStore(StateStore):
    """Hosted Firestore StateStore using @firestore.transactional under tenants/{t}/incidents/{i}."""

    def __init__(self, project: Optional[str] = None, client: Any = None) -> None:
        self._db: Any = client
        self._ready = False
        self.error: Optional[str] = None
        if self._db is not None:
            self._ready = True
        else:
            proj = (project or os.getenv("FIRESTORE_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT") or "").strip()
            if not proj:
                self.error = "FIRESTORE_PROJECT or GOOGLE_CLOUD_PROJECT is not configured"
            else:
                try:
                    from google.cloud import firestore  # type: ignore[import]

                    self._db = firestore.Client(project=proj)
                    self._ready = True
                except Exception as exc:
                    self.error = f"Firestore initialization failed: {type(exc).__name__}"
                    logger.error("FirestoreStateStore init failed: %s", exc)

    @property
    def backend_name(self) -> str:
        return "firestore"

    @property
    def ready(self) -> bool:
        return self._ready and self._db is not None

    def _require_db(self) -> Any:
        if not self.ready:
            raise StoreError(self.error or "Firestore store is not ready")
        return self._db

    def _tenant_ref(self, tenant_id: str) -> Any:
        return self._require_db().collection("tenants").document(tenant_id)

    def _incident_ref(self, tenant_id: str, incident_id: str) -> Any:
        return self._tenant_ref(tenant_id).collection("incidents").document(incident_id)

    def _config_ref(self) -> Any:
        return self._require_db().collection("config").document("runtime_quotas")

    def get_runtime_quota_config(self) -> RuntimeQuotaConfig:
        snap = self._config_ref().get()
        if not snap.exists:
            return RuntimeQuotaConfig.from_env()
        try:
            return RuntimeQuotaConfig.model_validate(snap.to_dict())
        except Exception:
            return RuntimeQuotaConfig.from_env()

    def update_runtime_quota_config(
        self,
        update: RuntimeQuotaUpdateRequest,
        *,
        updated_by: str = "admin",
    ) -> RuntimeQuotaConfig:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        cfg_ref = self._config_ref()
        now_iso = _utc_now_iso()

        @firestore.transactional
        def _txn(transaction: Any) -> RuntimeQuotaConfig:
            snap = cfg_ref.get(transaction=transaction)
            current = (
                RuntimeQuotaConfig.model_validate(snap.to_dict())
                if snap.exists
                else RuntimeQuotaConfig.from_env()
            )
            patch = update.model_dump(exclude_none=True)
            patch["updated_at"] = now_iso
            patch["updated_by"] = updated_by
            validated = RuntimeQuotaConfig.model_validate(current.model_copy(update=patch).model_dump())
            transaction.set(cfg_ref, validated.model_dump(mode="json"))
            return validated

        result = _txn(db.transaction())
        self.append_audit_entry(
            "system-admin",
            "runtime_quotas",
            "runtime_quota_updated",
            result.model_dump(mode="json"),
        )
        return result

    def get_daily_usage(self, day_utc: Optional[str] = None) -> dict[str, Any]:
        db = self._require_db()
        key = day_utc or _utc_day_key()
        snap = db.collection("quota_daily").document(key).get()
        if not snap.exists:
            return {"day_utc": key, "session_count": 0, "voice_seconds_used": 0}
        data = snap.to_dict() or {}
        return {
            "day_utc": key,
            "session_count": int(data.get("session_count", 0) or 0),
            "voice_seconds_used": int(data.get("voice_seconds_used", 0) or 0),
        }

    def acquire_voice_lease(self, session_id: str, *, tenant_id: str = "", ttl_seconds: int = 30) -> dict[str, Any]:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        now_dt = _utc_now()
        now_iso = now_dt.isoformat().replace("+00:00", "Z")
        exp_iso = (now_dt + timedelta(seconds=max(5, ttl_seconds))).isoformat().replace("+00:00", "Z")
        day_key = _utc_day_key(now_iso)
        cfg_ref = self._config_ref()
        day_ref = db.collection("quota_daily").document(day_key)
        lease_col = db.collection("voice_leases")
        lease_ref = lease_col.document(session_id)

        @firestore.transactional
        def _txn(transaction: Any) -> dict[str, Any]:
            cfg_snap = cfg_ref.get(transaction=transaction)
            cfg = (
                RuntimeQuotaConfig.model_validate(cfg_snap.to_dict())
                if cfg_snap.exists
                else RuntimeQuotaConfig.from_env()
            )
            if cfg.emergency_shutdown:
                raise StoreQuotaError("Service temporarily paused by administrator kill switch.")
            if not cfg.voice_enabled:
                raise StoreQuotaError("Voice mode is temporarily disabled by administrator.")

            day_snap = day_ref.get(transaction=transaction)
            daily_voice = int((day_snap.to_dict() or {}).get("voice_seconds_used", 0) or 0) if day_snap.exists else 0
            if daily_voice >= cfg.daily_voice_seconds_limit:
                raise StoreQuotaError("Aggregate daily voice quota exhausted.")

            own_snap = lease_ref.get(transaction=transaction)
            if own_snap.exists and not _is_expired(str((own_snap.to_dict() or {}).get("expires_at", "")), now_iso):
                raise StoreQuotaError("Voice session is already connected on another socket.")

            active_count = 0
            expired_refs: list[Any] = []
            for d in lease_col.stream():
                if d.id == session_id:
                    continue
                ldata = d.to_dict() or {}
                if _is_expired(str(ldata.get("expires_at", "")), now_iso):
                    expired_refs.append(lease_col.document(d.id))
                else:
                    active_count += 1

            if active_count >= cfg.concurrent_voice_sessions_limit:
                raise StoreQuotaError(
                    f"Concurrent voice connection limit ({cfg.concurrent_voice_sessions_limit}) reached; please retry shortly."
                )

            for er in expired_refs:
                transaction.delete(er)
            transaction.set(
                lease_ref,
                {
                    "session_id": session_id,
                    "tenant_id": tenant_id,
                    "acquired_at": now_iso,
                    "expires_at": exp_iso,
                },
            )
            return {"session_id": session_id, "active_count": active_count + 1, "expires_at": exp_iso}

        return _txn(db.transaction())

    def renew_voice_lease(self, session_id: str, *, ttl_seconds: int = 30) -> None:
        exp_iso = (_utc_now() + timedelta(seconds=max(5, ttl_seconds))).isoformat().replace("+00:00", "Z")
        lease_ref = self._require_db().collection("voice_leases").document(session_id)
        if lease_ref.get().exists:
            lease_ref.set({"expires_at": exp_iso}, merge=True)

    def release_voice_lease(self, session_id: str) -> None:
        try:
            self._require_db().collection("voice_leases").document(session_id).delete()
        except Exception:
            pass

    def count_active_voice_leases(self) -> int:
        now_iso = _utc_now_iso()
        docs = self._require_db().collection("voice_leases").stream()
        return sum(1 for d in docs if not _is_expired(str((d.to_dict() or {}).get("expires_at", "")), now_iso))

    def create_session(self, session: DemoSessionInfo) -> DemoSessionInfo:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        now_iso = _utc_now_iso()
        day_key = _utc_day_key(now_iso)
        sess_ref = db.collection("sessions").document(session.session_id)
        day_ref = db.collection("quota_daily").document(day_key)
        cfg_ref = self._config_ref()

        @firestore.transactional
        def _txn(transaction: Any) -> DemoSessionInfo:
            cfg_snap = cfg_ref.get(transaction=transaction)
            cfg = (
                RuntimeQuotaConfig.model_validate(cfg_snap.to_dict())
                if cfg_snap.exists
                else RuntimeQuotaConfig.from_env()
            )
            if cfg.emergency_shutdown:
                raise StoreQuotaError("Service temporarily paused by administrator kill switch.")
            max_concurrent = cfg.concurrent_sessions_limit
            max_daily = cfg.daily_visitor_sessions_limit

            exists_snap = sess_ref.get(transaction=transaction)
            day_snap = day_ref.get(transaction=transaction)
            if not exists_snap.exists:
                active_count = 0
                for d in db.collection("sessions").stream():
                    data = d.to_dict()
                    if not data:
                        continue
                    try:
                        s_obj = DemoSessionInfo.model_validate(data)
                    except Exception:
                        continue
                    if _session_is_active(s_obj, now_iso):
                        active_count += 1
                if active_count >= max_concurrent:
                    raise StoreQuotaError(
                        f"Concurrent active session limit ({max_concurrent}) reached; please retry shortly."
                    )
                day_data = day_snap.to_dict() or {} if day_snap.exists else {}
                daily_count = int(day_data.get("session_count", 0) or 0)
                daily_voice = int(day_data.get("voice_seconds_used", 0) or 0)
                if daily_count >= max_daily:
                    raise StoreQuotaError(f"Daily session limit ({max_daily}) reached.")
                transaction.set(
                    day_ref,
                    {
                        "day_utc": day_key,
                        "session_count": daily_count + 1,
                        "voice_seconds_used": daily_voice,
                    },
                )
            transaction.set(sess_ref, session.model_dump(mode="json"))
            return session

        return _txn(db.transaction())

    def get_session(self, session_id: str) -> Optional[DemoSessionInfo]:
        db = self._require_db()
        snap = db.collection("sessions").document(session_id).get()
        if not snap.exists:
            return None
        return DemoSessionInfo.model_validate(snap.to_dict())

    def touch_session(self, session_id: str, idle_expires_at: str) -> Optional[DemoSessionInfo]:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        ref = db.collection("sessions").document(session_id)

        @firestore.transactional
        def _txn(transaction: Any) -> Optional[DemoSessionInfo]:
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                return None
            session = DemoSessionInfo.model_validate(snap.to_dict())
            updated = session.model_copy(update={"idle_expires_at": idle_expires_at})
            transaction.set(ref, updated.model_dump(mode="json"))
            return updated

        return _txn(db.transaction())

    def consume_session_quota(
        self,
        session_id: str,
        *,
        turns: int = 0,
        voice_seconds: int = 0,
        tool_calls: int = 0,
        argon_calls: int = 0,
        reasoning_calls: int = 0,
        for_verification: bool = False,
    ) -> DemoSessionInfo:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        day_key = _utc_day_key()
        ref = db.collection("sessions").document(session_id)
        cfg_ref = self._config_ref()
        day_ref = db.collection("quota_daily").document(day_key)

        @firestore.transactional
        def _txn(transaction: Any) -> DemoSessionInfo:
            snap = ref.get(transaction=transaction)
            cfg_snap = cfg_ref.get(transaction=transaction)
            day_snap = day_ref.get(transaction=transaction)
            if not snap.exists:
                raise StoreNotFoundError(f"Session {session_id} not found")
            session = DemoSessionInfo.model_validate(snap.to_dict())
            cfg = (
                RuntimeQuotaConfig.model_validate(cfg_snap.to_dict())
                if cfg_snap.exists
                else RuntimeQuotaConfig.from_env()
            )
            day_data = day_snap.to_dict() or {} if day_snap.exists else {}
            daily_sessions = int(day_data.get("session_count", 0) or 0)
            daily_voice = int(day_data.get("voice_seconds_used", 0) or 0)
            updated = _apply_session_quota_delta(
                session,
                turns=turns,
                voice_seconds=voice_seconds,
                tool_calls=tool_calls,
                argon_calls=argon_calls,
                reasoning_calls=reasoning_calls,
                for_verification=for_verification,
                config=cfg,
                daily_voice_seconds_used=daily_voice,
            )
            transaction.set(ref, updated.model_dump(mode="json"))
            if voice_seconds > 0:
                transaction.set(
                    day_ref,
                    {
                        "day_utc": day_key,
                        "session_count": daily_sessions,
                        "voice_seconds_used": daily_voice + voice_seconds,
                    },
                )
            return updated

        return _txn(db.transaction())

    def create_incident(self, incident: IncidentRecord) -> IncidentRecord:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        ref = self._incident_ref(incident.tenant_id, incident.incident_id)

        @firestore.transactional
        def _txn(transaction: Any) -> IncidentRecord:
            snap = ref.get(transaction=transaction)
            if snap.exists:
                raise StoreConflictError(f"Incident {incident.incident_id} already exists")
            transaction.set(ref, incident.model_dump(mode="json"))
            return incident

        return _txn(db.transaction())

    def get_incident(self, tenant_id: str, incident_id: str) -> Optional[IncidentRecord]:
        snap = self._incident_ref(tenant_id, incident_id).get()
        if not snap.exists:
            return None
        return IncidentRecord.model_validate(snap.to_dict())

    def list_incidents(self, tenant_id: str, *, status: Optional[str] = None, limit: int = 50) -> list[IncidentRecord]:
        docs = self._tenant_ref(tenant_id).collection("incidents").stream()
        items = [IncidentRecord.model_validate(d.to_dict()) for d in docs]
        if status:
            items = [i for i in items if i.status.value == status]
        items.sort(key=lambda i: i.updated_at, reverse=True)
        return items[: max(1, min(limit, 200))]

    def find_incident_by_trace_or_signature(self, tenant_id: str, trace_id: str, signature: str) -> Optional[IncidentRecord]:
        items = [i for i in self.list_incidents(tenant_id, limit=200) if i.status != IncidentStatus.RESOLVED]
        for inc in items:
            if inc.trace_id == trace_id:
                return inc
        for inc in items:
            if signature and inc.signature == signature:
                return inc
        return None

    def update_incident_cas(
        self,
        tenant_id: str,
        incident_id: str,
        expected_revision: int,
        updates: dict[str, Any],
    ) -> IncidentRecord:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        ref = self._incident_ref(tenant_id, incident_id)

        @firestore.transactional
        def _txn(transaction: Any) -> IncidentRecord:
            snap = ref.get(transaction=transaction)
            if not snap.exists:
                raise StoreNotFoundError(f"Incident {incident_id} not found")
            current = IncidentRecord.model_validate(snap.to_dict())
            if current.revision != expected_revision:
                raise StoreConflictError(
                    f"CAS conflict on incident {incident_id}: expected {expected_revision}, got {current.revision}"
                )
            merged = current.model_dump(mode="python")
            merged.update(updates)
            merged["revision"] = expected_revision + 1
            merged.setdefault("updated_at", _utc_now_iso())
            updated = IncidentRecord.model_validate(merged)
            transaction.set(ref, updated.model_dump(mode="json"))
            return updated

        return _txn(db.transaction())

    def append_event(
        self,
        tenant_id: str,
        incident_id: str,
        event_type: str,
        revision: int,
        payload: dict[str, Any],
        turn_id: Optional[str] = None,
    ) -> CanonicalEventEnvelope:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        inc_ref = self._incident_ref(tenant_id, incident_id)
        seq_ref = inc_ref.collection("meta").document("event_seq")
        events_col = inc_ref.collection("events")

        @firestore.transactional
        def _txn(transaction: Any) -> CanonicalEventEnvelope:
            inc_snap = inc_ref.get(transaction=transaction)
            if not inc_snap.exists:
                raise StoreNotFoundError(f"Incident {incident_id} not found")
            seq_snap = seq_ref.get(transaction=transaction)
            last_seq = int((seq_snap.to_dict() or {}).get("last_seq", 0)) if seq_snap.exists else 0
            next_seq = last_seq + 1
            envelope = CanonicalEventEnvelope(
                schema_version=1,
                event_id=f"evt-{uuid.uuid4().hex[:12]}",
                seq=next_seq,
                incident_id=incident_id,
                turn_id=turn_id,
                revision=revision,
                ts=_utc_now_iso(),
                type=EventType(event_type),
                payload=payload,
            )
            transaction.set(seq_ref, {"last_seq": next_seq})
            transaction.set(events_col.document(f"{next_seq:010d}"), envelope.model_dump(mode="json"))
            return envelope

        return _txn(db.transaction())

    def list_events(self, tenant_id: str, incident_id: str, *, after_seq: int = 0) -> list[CanonicalEventEnvelope]:
        docs = self._incident_ref(tenant_id, incident_id).collection("events").order_by("seq").stream()
        out = [CanonicalEventEnvelope.model_validate(d.to_dict()) for d in docs]
        return [e for e in out if e.seq > after_seq]

    def save_artifacts(self, tenant_id: str, incident_id: str, artifacts: list[TypedArtifact]) -> None:
        if not artifacts:
            return
        col = self._incident_ref(tenant_id, incident_id).collection("evidence")
        for art in artifacts:
            col.document(art.artifact_id).set(art.model_dump(mode="json"))

    def list_artifacts(self, tenant_id: str, incident_id: str) -> list[TypedArtifact]:
        docs = self._incident_ref(tenant_id, incident_id).collection("evidence").stream()
        items = [TypedArtifact.model_validate(d.to_dict()) for d in docs]
        items.sort(key=lambda a: (a.revision, a.created_at))
        return items

    def create_proposal(self, proposal: ProposalRecord) -> ProposalRecord:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        ref = self._incident_ref(proposal.tenant_id, proposal.incident_id).collection("proposals").document(proposal.proposal_id)
        index_ref = self._tenant_ref(proposal.tenant_id).collection("proposal_index").document(proposal.proposal_id)

        @firestore.transactional
        def _txn(transaction: Any) -> ProposalRecord:
            if ref.get(transaction=transaction).exists:
                raise StoreConflictError(f"Proposal {proposal.proposal_id} already exists")
            transaction.set(ref, proposal.model_dump(mode="json"))
            transaction.set(index_ref, {"incident_id": proposal.incident_id})
            return proposal

        return _txn(db.transaction())

    def create_proposal_cas(
        self,
        *,
        tenant_id: str,
        incident_id: str,
        expected_revision: int,
        incident_updates: dict[str, Any],
        proposal_builder: Callable[[IncidentRecord, int], tuple[ProposalRecord, list[TypedArtifact]]],
        supersede_reason: str = "replaced_by_new_proposal",
    ) -> tuple[IncidentRecord, ProposalRecord, int]:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        inc_ref = self._incident_ref(tenant_id, incident_id)
        prop_col = inc_ref.collection("proposals")
        ev_col = inc_ref.collection("evidence")

        @firestore.transactional
        def _txn(transaction: Any) -> tuple[IncidentRecord, ProposalRecord, int]:
            inc_snap = inc_ref.get(transaction=transaction)
            if not inc_snap.exists:
                raise StoreNotFoundError(f"Incident {incident_id} not found")
            incident = IncidentRecord.model_validate(inc_snap.to_dict())
            if incident.revision != expected_revision:
                raise StoreConflictError(
                    f"Incident revision mismatch: expected {expected_revision}, actual {incident.revision}"
                )

            prop_snaps = (
                list(prop_col.get(transaction=transaction))
                if hasattr(prop_col, "get")
                else [prop_col.document(d.id).get(transaction=transaction) for d in prop_col.stream()]
            )
            existing_props = [ProposalRecord.model_validate(s.to_dict()) for s in prop_snaps if s.exists]
            max_action_rev = max((p.action_revision for p in existing_props), default=0)
            superseded_count = 0
            for prop in existing_props:
                if prop.status == "pending":
                    updated = prop.model_copy(
                        update={
                            "status": "superseded",
                            "superseded_by": f"invalidated:{supersede_reason[:64]}",
                        }
                    )
                    transaction.set(prop_col.document(prop.proposal_id), updated.model_dump(mode="json"))
                    superseded_count += 1

            now_iso = _utc_now_iso()
            next_rev = incident.revision + 1
            clean_updates = {k: v for k, v in incident_updates.items() if k != "revision"}
            updated_inc = IncidentRecord.model_validate(
                {**incident.model_dump(), **clean_updates, "revision": next_rev, "updated_at": now_iso}
            )
            proposal, artifacts = proposal_builder(updated_inc, max_action_rev + 1)

            transaction.set(inc_ref, updated_inc.model_dump(mode="json"))
            transaction.set(prop_col.document(proposal.proposal_id), proposal.model_dump(mode="json"))
            transaction.set(
                self._tenant_ref(tenant_id).collection("proposal_index").document(proposal.proposal_id),
                {"incident_id": incident_id},
            )
            for art in artifacts:
                transaction.set(ev_col.document(art.artifact_id), art.model_dump(mode="json"))
            return updated_inc, proposal, superseded_count

        return _txn(db.transaction())

    def get_proposal(self, tenant_id: str, proposal_id: str) -> Optional[ProposalRecord]:
        idx = self._tenant_ref(tenant_id).collection("proposal_index").document(proposal_id).get()
        if not idx.exists:
            return None
        incident_id = (idx.to_dict() or {}).get("incident_id")
        if not incident_id:
            return None
        snap = self._incident_ref(tenant_id, str(incident_id)).collection("proposals").document(proposal_id).get()
        if not snap.exists:
            return None
        prop = ProposalRecord.model_validate(snap.to_dict())
        if prop.status == "pending" and _is_expired(prop.expires_at):
            return prop.model_copy(update={"status": "expired"})
        return prop

    def list_proposals(self, tenant_id: str, incident_id: str) -> list[ProposalRecord]:
        docs = self._incident_ref(tenant_id, incident_id).collection("proposals").stream()
        out: list[ProposalRecord] = []
        for d in docs:
            prop = ProposalRecord.model_validate(d.to_dict())
            if prop.status == "pending" and _is_expired(prop.expires_at):
                prop = prop.model_copy(update={"status": "expired"})
            out.append(prop)
        out.sort(key=lambda p: (p.action_revision, p.created_at))
        return out

    def supersede_pending_proposals(
        self,
        tenant_id: str,
        incident_id: str,
        reason: str,
        superseded_by: Optional[str] = None,
    ) -> int:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        col = self._incident_ref(tenant_id, incident_id).collection("proposals")

        @firestore.transactional
        def _txn(transaction: Any) -> int:
            docs = list(col.stream())
            snaps = [(col.document(d.id), col.document(d.id).get(transaction=transaction)) for d in docs]
            count = 0
            for ref, snap in snaps:
                if not snap.exists:
                    continue
                prop = ProposalRecord.model_validate(snap.to_dict())
                if prop.status == "pending":
                    updated = prop.model_copy(
                        update={
                            "status": "superseded",
                            "superseded_by": superseded_by or f"invalidated:{reason[:64]}",
                        }
                    )
                    transaction.set(ref, updated.model_dump(mode="json"))
                    count += 1
            return count

        return _txn(db.transaction())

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
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        idx = self._tenant_ref(tenant_id).collection("proposal_index").document(proposal_id).get()
        if not idx.exists:
            raise StoreNotFoundError(f"Proposal {proposal_id} not found")
        incident_id = str((idx.to_dict() or {}).get("incident_id", ""))
        if not incident_id:
            raise StoreNotFoundError(f"Proposal {proposal_id} not found")

        inc_ref = self._incident_ref(tenant_id, incident_id)
        prop_ref = inc_ref.collection("proposals").document(proposal_id)

        @firestore.transactional
        def _txn(transaction: Any) -> tuple[ProposalRecord, Optional[OperationRecord]]:
            prop_snap = prop_ref.get(transaction=transaction)
            inc_snap = inc_ref.get(transaction=transaction)
            if not prop_snap.exists:
                raise StoreNotFoundError(f"Proposal {proposal_id} not found")
            if not inc_snap.exists:
                raise StoreNotFoundError(f"Incident {incident_id} not found")

            proposal = ProposalRecord.model_validate(prop_snap.to_dict())
            incident = IncidentRecord.model_validate(inc_snap.to_dict())

            if proposal.status == "pending" and _is_expired(proposal.expires_at, now_iso):
                expired = proposal.model_copy(update={"status": "expired"})
                transaction.set(prop_ref, expired.model_dump(mode="json"))
                raise StoreConflictError(f"Proposal {proposal_id} has expired")

            old_updated, new_prop, operation, next_incident = _prepare_proposal_decision(
                proposal=proposal,
                incident=incident,
                actor_id=actor_id,
                session_id=session_id,
                decision=decision,
                now_iso=now_iso,
            )

            # Firestore requires ALL transactional reads BEFORE any transactional writes.
            apr_lock = None
            mrk_lock = None
            if operation is not None:
                apr_lock = self._tenant_ref(tenant_id).collection("approval_locks").document(operation.approval_id)
                mrk_lock = self._tenant_ref(tenant_id).collection("marker_locks").document(operation.request_marker)
                if apr_lock.get(transaction=transaction).exists or mrk_lock.get(transaction=transaction).exists:
                    raise StoreConflictError("Duplicate approval_id or request_marker blocked")

            transaction.set(prop_ref, old_updated.model_dump(mode="json"))
            if new_prop is not None:
                new_ref = inc_ref.collection("proposals").document(new_prop.proposal_id)
                new_idx = self._tenant_ref(tenant_id).collection("proposal_index").document(new_prop.proposal_id)
                transaction.set(new_ref, new_prop.model_dump(mode="json"))
                transaction.set(new_idx, {"incident_id": incident_id})

            if operation is not None and apr_lock is not None and mrk_lock is not None:
                transaction.create(apr_lock, {"operation_id": operation.operation_id})
                transaction.create(mrk_lock, {"operation_id": operation.operation_id})
                op_ref = inc_ref.collection("operations").document(operation.operation_id)
                op_idx = self._tenant_ref(tenant_id).collection("operation_index").document(operation.operation_id)
                transaction.set(op_ref, operation.model_dump(mode="json"))
                transaction.set(op_idx, {"incident_id": incident_id})

            transaction.set(inc_ref, next_incident.model_dump(mode="json"))
            return (new_prop if new_prop is not None else old_updated), operation

        return _txn(db.transaction())

    def get_operation(self, tenant_id: str, operation_id: str) -> Optional[OperationRecord]:
        idx = self._tenant_ref(tenant_id).collection("operation_index").document(operation_id).get()
        if not idx.exists:
            return None
        incident_id = (idx.to_dict() or {}).get("incident_id")
        if not incident_id:
            return None
        snap = self._incident_ref(tenant_id, str(incident_id)).collection("operations").document(operation_id).get()
        if not snap.exists:
            return None
        return OperationRecord.model_validate(snap.to_dict())

    def list_operations(self, tenant_id: str, incident_id: str) -> list[OperationRecord]:
        docs = self._incident_ref(tenant_id, incident_id).collection("operations").stream()
        items = [OperationRecord.model_validate(d.to_dict()) for d in docs]
        items.sort(key=lambda o: o.created_at)
        return items

    def update_operation(self, tenant_id: str, operation: OperationRecord) -> OperationRecord:
        if operation.tenant_id != tenant_id:
            raise StoreForbiddenError("Operation tenant mismatch")
        op_ref = self._incident_ref(tenant_id, operation.incident_id).collection("operations").document(operation.operation_id)
        op_ref.set(operation.model_dump(mode="json"))
        return operation

    def claim_operation_effect_cas(
        self,
        tenant_id: str,
        operation_id: str,
        effect_key: str,
        *,
        allowed_statuses: tuple[EffectStatus, ...] = (EffectStatus.PENDING,),
    ) -> Optional[OperationRecord]:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        idx = self._tenant_ref(tenant_id).collection("operation_index").document(operation_id).get()
        if not idx.exists:
            raise StoreNotFoundError(f"Operation {operation_id} not found")
        incident_id = str((idx.to_dict() or {}).get("incident_id", ""))
        if not incident_id:
            raise StoreNotFoundError(f"Operation {operation_id} not found")
        op_ref = self._incident_ref(tenant_id, incident_id).collection("operations").document(operation_id)

        @firestore.transactional
        def _txn(transaction: Any) -> Optional[OperationRecord]:
            snap = op_ref.get(transaction=transaction)
            if not snap.exists:
                raise StoreNotFoundError(f"Operation {operation_id} not found")
            op = OperationRecord.model_validate(snap.to_dict())
            if op.effects.get(effect_key) not in allowed_statuses:
                return None
            effects = dict(op.effects)
            effects[effect_key] = EffectStatus.IN_FLIGHT
            updated = op.model_copy(
                update={
                    "status": OperationStatus.EXECUTING,
                    "attempts": op.attempts + 1,
                    "effects": effects,
                    "updated_at": _utc_now_iso(),
                }
            )
            transaction.set(op_ref, updated.model_dump(mode="json"))
            return updated

        return _txn(db.transaction())

    def record_operation_effect_cas(
        self,
        tenant_id: str,
        operation_id: str,
        effect_key: str,
        *,
        new_status: EffectStatus,
        receipt: Any = None,
        last_error: Optional[str] = None,
    ) -> OperationRecord:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        idx = self._tenant_ref(tenant_id).collection("operation_index").document(operation_id).get()
        if not idx.exists:
            raise StoreNotFoundError(f"Operation {operation_id} not found")
        incident_id = str((idx.to_dict() or {}).get("incident_id", ""))
        if not incident_id:
            raise StoreNotFoundError(f"Operation {operation_id} not found")
        op_ref = self._incident_ref(tenant_id, incident_id).collection("operations").document(operation_id)

        @firestore.transactional
        def _txn(transaction: Any) -> OperationRecord:
            snap = op_ref.get(transaction=transaction)
            if not snap.exists:
                raise StoreNotFoundError(f"Operation {operation_id} not found")
            op = OperationRecord.model_validate(snap.to_dict())
            effects = dict(op.effects)
            effects[effect_key] = new_status
            receipts = list(op.receipts)
            if receipt is not None:
                receipts.append(receipt)
            statuses = set(effects.values())
            if statuses == {EffectStatus.VERIFIED}:
                op_status = OperationStatus.COMPLETED
            elif EffectStatus.IN_FLIGHT in statuses:
                op_status = OperationStatus.EXECUTING
            elif EffectStatus.VERIFIED in statuses:
                op_status = OperationStatus.PARTIAL
            elif EffectStatus.UNKNOWN in statuses:
                op_status = OperationStatus.UNKNOWN
            elif EffectStatus.PENDING in statuses:
                op_status = OperationStatus.EXECUTING
            else:
                op_status = OperationStatus.FAILED
            updated = op.model_copy(
                update={
                    "status": op_status,
                    "effects": effects,
                    "receipts": receipts,
                    "last_error": last_error if last_error is not None else op.last_error,
                    "updated_at": _utc_now_iso(),
                }
            )
            transaction.set(op_ref, updated.model_dump(mode="json"))
            return updated

        return _txn(db.transaction())

    def save_verification(self, tenant_id: str, incident_id: str, verification: SandboxRegressionResult) -> None:
        vid = f"ver-{uuid.uuid4().hex[:10]}"
        self._incident_ref(tenant_id, incident_id).collection("verifications").document(vid).set(
            verification.model_dump(mode="json")
        )

    def list_verifications(self, tenant_id: str, incident_id: str) -> list[SandboxRegressionResult]:
        docs = self._incident_ref(tenant_id, incident_id).collection("verifications").stream()
        items = [SandboxRegressionResult.model_validate(d.to_dict()) for d in docs]
        items.sort(key=lambda v: v.verified_at)
        return items

    def append_audit_entry(self, tenant_id: str, incident_id: str, step: str, payload: dict[str, Any]) -> dict[str, Any]:
        from google.cloud import firestore  # type: ignore[import]

        db = self._require_db()
        meta_ref = self._tenant_ref(tenant_id).collection("audit_meta").document("head")
        audit_col = self._tenant_ref(tenant_id).collection("audit")

        @firestore.transactional
        def _txn(transaction: Any) -> dict[str, Any]:
            snap = meta_ref.get(transaction=transaction)
            data = snap.to_dict() if snap.exists else {}
            seq = int((data or {}).get("seq", 0)) + 1
            prev_hash = str((data or {}).get("hash", "0" * 64))
            ts = _utc_now_iso()
            body = {
                "seq": seq,
                "ts": ts,
                "tenant_id": tenant_id,
                "incident_id": incident_id,
                "step": step,
                "payload": payload,
            }
            entry_hash = hashlib.sha256((prev_hash + canonical_json_dumps(body)).encode("utf-8")).hexdigest()
            full_entry = {**body, "prev_hash": prev_hash, "hash": entry_hash}
            transaction.set(meta_ref, {"seq": seq, "hash": entry_hash})
            transaction.set(audit_col.document(f"{seq:010d}"), full_entry)
            return full_entry

        return _txn(db.transaction())

    def list_audit_entries(self, tenant_id: str, incident_id: Optional[str] = None) -> list[dict[str, Any]]:
        docs = self._tenant_ref(tenant_id).collection("audit").order_by("seq").stream()
        entries = [d.to_dict() for d in docs]
        if incident_id:
            return [e for e in entries if e.get("incident_id") == incident_id]
        return entries

    def verify_tenant_audit_chain(self, tenant_id: str) -> dict[str, Any]:
        return _verify_audit_entries(self.list_audit_entries(tenant_id))

    def save_knowledge_summary(self, tenant_id: str, summary: dict[str, Any]) -> None:
        self._tenant_ref(tenant_id).collection("knowledge").document(str(summary["summary_id"])).set(summary)

    def list_knowledge_summaries(self, tenant_id: str) -> list[dict[str, Any]]:
        docs = self._tenant_ref(tenant_id).collection("knowledge").stream()
        return [d.to_dict() for d in docs]

    def save_checkpoint(self, tenant_id: str, incident_id: str, checkpoint: dict[str, Any]) -> dict[str, Any]:
        now_iso = _utc_now_iso()
        cp = {
            **checkpoint,
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "checkpoint_id": str(checkpoint.get("checkpoint_id") or f"chk-{uuid.uuid4().hex[:10]}"),
            "updated_at": now_iso,
        }
        self._incident_ref(tenant_id, incident_id).collection("workflow_checkpoints").document("latest").set(cp)
        return cp

    def get_checkpoint(self, tenant_id: str, incident_id: str) -> Optional[dict[str, Any]]:
        snap = self._incident_ref(tenant_id, incident_id).collection("workflow_checkpoints").document("latest").get()
        if not snap.exists:
            return None
        return snap.to_dict()

    def save_attachment(
        self,
        tenant_id: str,
        incident_id: str,
        session_id: str,
        attachment: dict[str, Any],
    ) -> dict[str, Any]:
        from google.cloud import firestore  # type: ignore[import]

        size_bytes = int(attachment.get("size_bytes") or 0)
        if size_bytes > _max_attachment_bytes():
            raise StoreValidationError(f"Attachment exceeds per-file limit of {_max_attachment_bytes():,} bytes")
        max_files = _max_attachments_count()
        max_total = _max_total_attachment_bytes()
        db = self._require_db()
        inc_ref = self._incident_ref(tenant_id, incident_id)
        sess_ref = db.collection("sessions").document(session_id)
        att_id = str(attachment.get("attachment_id") or f"att-{uuid.uuid4().hex[:10]}")
        now_iso = str(attachment.get("created_at") or _utc_now_iso())
        rec = {
            **attachment,
            "attachment_id": att_id,
            "tenant_id": tenant_id,
            "incident_id": incident_id,
            "created_at": now_iso,
        }
        att_ref = inc_ref.collection("attachments").document(att_id)

        @firestore.transactional
        def _txn(transaction: Any) -> dict[str, Any]:
            if not inc_ref.get(transaction=transaction).exists:
                raise StoreNotFoundError(f"Incident {incident_id} not found")
            s_snap = sess_ref.get(transaction=transaction)
            if not s_snap.exists:
                raise StoreNotFoundError(f"Session {session_id} not found")
            session = DemoSessionInfo.model_validate(s_snap.to_dict())
            if session.attachments_count + 1 > max_files:
                raise StoreQuotaError(f"Session attachment count limit ({max_files} files) reached")
            if session.attachments_total_bytes + size_bytes > max_total:
                raise StoreQuotaError(f"Session total attachment size limit ({max_total:,} bytes) reached")
            updated_sess = session.model_copy(
                update={
                    "attachments_count": session.attachments_count + 1,
                    "attachments_total_bytes": session.attachments_total_bytes + size_bytes,
                }
            )
            transaction.set(sess_ref, updated_sess.model_dump(mode="json"))
            transaction.set(att_ref, rec)
            return rec

        return _txn(db.transaction())

    def get_attachment(self, tenant_id: str, incident_id: str, attachment_id: str) -> Optional[dict[str, Any]]:
        snap = self._incident_ref(tenant_id, incident_id).collection("attachments").document(attachment_id).get()
        if not snap.exists:
            return None
        return snap.to_dict()

    def list_attachments(self, tenant_id: str, incident_id: str) -> list[dict[str, Any]]:
        docs = self._incident_ref(tenant_id, incident_id).collection("attachments").stream()
        items = [d.to_dict() for d in docs if d.to_dict()]
        items.sort(key=lambda a: str(a.get("created_at") or ""))
        return items


_store_lock = threading.Lock()
_default_store: Optional[StateStore] = None


def get_state_store() -> StateStore:
    """Return the process-wide configured StateStore (SQLite locally, Firestore when configured)."""
    global _default_store
    if _default_store is not None:
        return _default_store
    with _store_lock:
        if _default_store is None:
            backend = os.getenv("STATE_BACKEND", "sqlite").strip().lower()
            app_mode = os.getenv("CAUSECALL_MODE", "local").strip().lower()
            if app_mode != "local" and backend != "firestore":
                raise RuntimeError(
                    "STATE_BACKEND=firestore is required outside local mode; silent SQLite fallback is prohibited"
                )
            if backend == "firestore":
                _default_store = FirestoreStateStore()
            else:
                _default_store = SQLiteStateStore()
    return _default_store


def set_state_store(store: Optional[StateStore]) -> None:
    """Override the process-wide StateStore (intended for isolated tests/startup)."""
    global _default_store
    with _store_lock:
        _default_store = store
