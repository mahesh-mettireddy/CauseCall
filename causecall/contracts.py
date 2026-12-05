"""Frozen shared Pydantic v2 contracts for CauseCall workstreams A, B, C, and D.

All REST, SSE, WebSocket, MCP, A2A, sandbox, and storage adapters MUST use these
canonical schemas and enums. Breaking changes require Lead review and contract tests.
"""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional
import hashlib
import json

from pydantic import BaseModel, ConfigDict, Field

from engine.schemas import PolicyAction, Severity, TicketClass


class IncidentStatus(str, Enum):
    DETECTED = "DETECTED"
    INVESTIGATING = "INVESTIGATING"
    NEEDS_EVIDENCE = "NEEDS_EVIDENCE"
    ROOT_CAUSE_VERIFIED = "ROOT_CAUSE_VERIFIED"
    ACTION_PROPOSED = "ACTION_PROPOSED"
    AWAITING_APPROVAL = "AWAITING_APPROVAL"
    EXECUTING = "EXECUTING"
    REMEDIATION_STAGED = "REMEDIATION_STAGED"
    VERIFYING = "VERIFYING"
    RESOLVED = "RESOLVED"
    FAILED = "FAILED"
    REOPENED = "REOPENED"


class ArtifactKind(str, Enum):
    EVIDENCE_CARD = "evidence_card"
    LOG_EXCERPT = "log_excerpt"
    CODE_DIFF = "code_diff"
    RUNBOOK = "runbook"
    ACTION_PREVIEW = "action_preview"
    EXTERNAL_RECEIPT = "external_receipt"
    REGRESSION_RESULT = "regression_result"
    TIMELINE = "timeline"


class ActionKind(str, Enum):
    CREATE_GITHUB_ISSUE = "create_github_issue"
    CREATE_JIRA_TICKET = "create_jira_ticket"
    CREATE_REMEDIATION_PR = "create_remediation_pr"
    STAGE_FIXED_ARTIFACT = "stage_fixed_artifact"
    COMPOSITE_REMEDIATION = "composite_remediation"


class EffectStatus(str, Enum):
    PENDING = "PENDING"
    IN_FLIGHT = "IN_FLIGHT"
    VERIFIED = "VERIFIED"
    UNKNOWN = "UNKNOWN"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"


class OperationStatus(str, Enum):
    RESERVED = "RESERVED"
    EXECUTING = "EXECUTING"
    COMPLETED = "COMPLETED"
    PARTIAL = "PARTIAL"
    UNKNOWN = "UNKNOWN"
    FAILED = "FAILED"


class EventType(str, Enum):
    TURN_STARTED = "turn_started"
    TRANSCRIPT_PARTIAL = "transcript_partial"
    TRANSCRIPT_FINAL = "transcript_final"
    TOOL_STARTED = "tool_started"
    TOOL_COMPLETED = "tool_completed"
    TOOL_FAILED = "tool_failed"
    EVIDENCE_VERIFIED = "evidence_verified"
    EVIDENCE_REJECTED = "evidence_rejected"
    REPORT_READY = "report_ready"
    PROPOSAL_READY = "proposal_ready"
    PROPOSAL_INVALIDATED = "proposal_invalidated"
    DECISION_RECORDED = "decision_recorded"
    OPERATION_RESERVED = "operation_reserved"
    EFFECT_PENDING = "effect_pending"
    EFFECT_VERIFIED = "effect_verified"
    EFFECT_UNKNOWN = "effect_unknown"
    EFFECT_FAILED = "effect_failed"
    REGRESSION_STARTED = "regression_started"
    REGRESSION_COMPLETED = "regression_completed"
    INCIDENT_RESOLVED = "incident_resolved"
    INCIDENT_REOPENED = "incident_reopened"
    TURN_CANCELLED = "turn_cancelled"
    TURN_PAUSED = "turn_paused"
    TURN_RESUMED = "turn_resumed"
    ROUTE_SELECTED = "route_selected"
    SPECIALIST_STARTED = "specialist_started"
    INDEPENDENT_VERIFICATION = "independent_verification"
    INVESTIGATION_REDIRECTED = "investigation_redirected"
    ACTION_EXECUTING = "action_executing"
    ERROR = "error"


class VoiceState(str, Enum):
    READY = "ready"
    CONNECTING = "connecting"
    LISTENING = "listening"
    INVESTIGATING = "investigating"
    SPEAKING = "speaking"
    AWAITING_APPROVAL = "awaiting_approval"
    RECONNECTING = "reconnecting"
    ERROR = "error"
    STOPPED = "stopped"
    UNAVAILABLE = "unavailable"


# ---------------------------------------------------------------------------
# Identity / Demo Session
# ---------------------------------------------------------------------------

def _env_int(name: str, default: int, *, minimum: int = 0) -> int:
    import os as _os

    raw = (_os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    import os as _os

    raw = (_os.getenv(name) or "").strip().lower()
    if not raw:
        return default
    return raw not in {"0", "false", "no", "off"}


class RuntimeQuotaConfig(BaseModel):
    """Durable, runtime-editable admission & usage limits (stored in Firestore config/runtime_quotas)."""

    daily_visitor_sessions_limit: int = Field(default=30, ge=0, le=10000)
    concurrent_sessions_limit: int = Field(default=6, ge=0, le=500)
    concurrent_voice_sessions_limit: int = Field(default=2, ge=0, le=100)
    voice_seconds_per_session_limit: int = Field(default=300, ge=0, le=3600)
    daily_voice_seconds_limit: int = Field(default=3600, ge=0, le=86400)
    turns_per_session_limit: int = Field(default=40, ge=0, le=1000)
    reasoning_attempts_per_session_limit: int = Field(default=5, ge=0, le=200)
    complex_escalations_per_session_limit: int = Field(default=1, ge=0, le=50)
    voice_enabled: bool = True
    emergency_shutdown: bool = False
    updated_at: Optional[str] = None
    updated_by: Optional[str] = None
    note: Optional[str] = Field(default=None, max_length=240)

    @classmethod
    def from_env(cls) -> "RuntimeQuotaConfig":
        return cls(
            daily_visitor_sessions_limit=_env_int("CAUSECALL_MAX_DAILY_SESSIONS", 30),
            concurrent_sessions_limit=_env_int("CAUSECALL_MAX_CONCURRENT_SESSIONS", 6),
            concurrent_voice_sessions_limit=_env_int("CAUSECALL_MAX_CONCURRENT_VOICE_SESSIONS", 2),
            voice_seconds_per_session_limit=_env_int("DEMO_QUOTA_VOICE_SECONDS", 300),
            daily_voice_seconds_limit=_env_int("CAUSECALL_DAILY_VOICE_SECONDS", 3600),
            turns_per_session_limit=_env_int("DEMO_QUOTA_TURNS", 40),
            reasoning_attempts_per_session_limit=_env_int("CAUSECALL_MAX_REASONING_ATTEMPTS", 5),
            complex_escalations_per_session_limit=_env_int("CAUSECALL_MAX_ARGON_CALLS", 1),
            voice_enabled=_env_bool("VOICE_ENABLED", True),
            emergency_shutdown=_env_bool("CAUSECALL_EMERGENCY_SHUTDOWN", False),
        )


class RuntimeQuotaUpdateRequest(BaseModel):
    """Validated partial administrator update to runtime quota limits."""

    model_config = ConfigDict(extra="forbid")

    daily_visitor_sessions_limit: Optional[int] = Field(default=None, ge=0, le=10000)
    concurrent_sessions_limit: Optional[int] = Field(default=None, ge=0, le=500)
    concurrent_voice_sessions_limit: Optional[int] = Field(default=None, ge=0, le=100)
    voice_seconds_per_session_limit: Optional[int] = Field(default=None, ge=0, le=3600)
    daily_voice_seconds_limit: Optional[int] = Field(default=None, ge=0, le=86400)
    turns_per_session_limit: Optional[int] = Field(default=None, ge=0, le=1000)
    reasoning_attempts_per_session_limit: Optional[int] = Field(default=None, ge=0, le=200)
    complex_escalations_per_session_limit: Optional[int] = Field(default=None, ge=0, le=50)
    voice_enabled: Optional[bool] = None
    emergency_shutdown: Optional[bool] = None
    note: Optional[str] = Field(default=None, max_length=240)


class DemoSessionCreateRequest(BaseModel):
    access_code: Optional[str] = Field(default=None, max_length=128)
    reviewer_label: str = Field(default="visitor", max_length=64)
    mode: Literal["reviewer", "guest", "visitor"] = "reviewer"


class DemoSessionInfo(BaseModel):
    session_id: str
    tenant_id: str
    actor_id: str
    role: Literal["visitor", "reviewer", "guest_readonly"]
    scopes: list[str]
    csrf_token: str
    expires_at: str
    idle_expires_at: Optional[str] = None
    quota_turns_remaining: int
    quota_voice_seconds_remaining: int
    turns_used: int = 0
    voice_seconds_used: int = 0
    tool_calls_used: int = 0
    tool_calls_limit: int = 30
    verification_calls_reserved: int = 5
    reasoning_calls_used: int = 0
    reasoning_calls_limit: int = 5
    argon_calls_used: int = 0
    argon_calls_limit: int = 1
    attachments_count: int = 0
    attachments_total_bytes: int = 0


# ---------------------------------------------------------------------------
# Sandbox Contracts (Stream A)
# ---------------------------------------------------------------------------

class SandboxTransferRequest(BaseModel):
    amount_minor: int = Field(..., gt=0, le=1_000_000_000)
    transfer_type: Literal["same_day", "standard", "neft", "rtgs"] = "same_day"
    tier: Literal["standard", "express"] = "standard"
    clock_case: Literal["early_morning_ist", "midday_ist", "after_cutoff_ist", "custom"] = "early_morning_ist"
    clock_override_utc: Optional[str] = Field(default=None, max_length=64)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    sender_account: str = Field(default="123456789012", max_length=32)
    beneficiary_account: str = Field(default="987654321098", max_length=32)
    artifact_id: Optional[Literal["bad", "fixed"]] = None
    tenant_id: Optional[str] = Field(default=None, max_length=64)


class SandboxTransactionResult(BaseModel):
    ok: bool
    status: str
    http_status: int
    transfer_id: str
    trace_id: str
    amount_minor: int
    fee_minor: int = 0
    currency: str = "INR"
    transfer_type: str
    tier: str = "standard"
    artifact_id: str
    runtime_sha: str
    evaluated_clock_utc: str
    evaluated_clock_ist: str
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    culprit_file: Optional[str] = None
    culprit_line: Optional[int] = None
    log_ids: list[str] = Field(default_factory=list)
    incident_id: Optional[str] = None
    deduplicated: bool = False


class SandboxRegressionRequest(BaseModel):
    incident_id: Optional[str] = None
    operation_id: Optional[str] = None
    artifact_id: Literal["bad", "fixed"] = "fixed"
    baseline_input: SandboxTransferRequest
    fresh_idempotency_key: str = Field(..., min_length=4, max_length=128)


class SandboxRegressionResult(BaseModel):
    passed: bool
    artifact_id: str
    runtime_sha: str
    pytest_passed: bool
    pytest_summary: str
    before_outcome: dict[str, Any]
    after_outcome: dict[str, Any]
    same_input_verified: bool
    trace_id: str
    ledger_record: dict[str, Any]
    verified_at: str


# ---------------------------------------------------------------------------
# Incident, Evidence, Typed Artifacts, Turns, Events
# ---------------------------------------------------------------------------

class TypedArtifact(BaseModel):
    artifact_id: str
    kind: ArtifactKind
    title: str
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    verification_level: Optional[str] = None
    provenance_key: Optional[str] = None
    revision: int = 1
    created_at: str


class IncidentRecord(BaseModel):
    incident_id: str
    tenant_id: str
    actor_id: str
    trace_id: str
    transfer_id: Optional[str] = None
    bad_sha: str
    fixed_sha: Optional[str] = None
    active_artifact_id: Literal["bad", "fixed"] = "bad"
    status: IncidentStatus = IncidentStatus.DETECTED
    revision: int = 1
    severity: Severity = Severity.P2
    ticket_class: Optional[TicketClass] = None
    owner_team: str = "team-payments"
    owner_assignee: Optional[str] = None
    title: str
    description: str
    signature: str
    culprit_files: list[str] = Field(default_factory=list)
    policy_action: Optional[PolicyAction] = None
    trust_score: Optional[float] = None
    verified_report_ref: Optional[str] = None
    last_transaction: Optional[dict[str, Any]] = None
    detected_at: str
    updated_at: str
    resolved_at: Optional[str] = None


class RoutingDecision(BaseModel):
    route: Literal["direct", "routine", "complex"] = "routine"
    technical_complexity: Literal["low", "medium", "high"] = "medium"
    evidence_uncertainty: Literal["low", "medium", "high"] = "medium"
    action_risk: Literal["none", "low", "high"] = "none"
    model: str = "gemini-4-hydrogen"
    specialists: list[str] = Field(default_factory=list)
    trigger_goldfish: bool = False
    rationale: str = ""


class IndependentVerificationSummary(BaseModel):
    invoked: bool = False
    status: Literal["skipped", "agreed", "disputed", "blocked_budget", "unavailable", "clarification_needed"] = "skipped"
    model: Optional[str] = None
    agreed: Optional[bool] = None
    findings: list[str] = Field(default_factory=list)
    disagreements: list[str] = Field(default_factory=list)
    clarification_question: Optional[str] = None
    argon_calls_used: int = 0
    latency_ms: Optional[int] = None


class TurnRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    selected_artifact_id: Optional[str] = Field(default=None, max_length=128)
    expected_revision: Optional[int] = None
    client_request_id: str = Field(..., min_length=4, max_length=128)
    modality: Literal["text", "voice", "a2a"] = "text"
    language_hint: Optional[str] = Field(default=None, max_length=32)
    steering_action: Optional[Literal["ask", "guide", "pause", "redirect", "resume", "stop"]] = None
    read_only: bool = False
    attachment_ids: list[str] = Field(default_factory=list)


class TurnResponse(BaseModel):
    turn_id: str
    incident_id: str
    revision: int
    status: IncidentStatus
    assistant_message: str
    report_id: Optional[str] = None
    proposal_id: Optional[str] = None
    artifacts: list[TypedArtifact] = Field(default_factory=list)
    abstention_reason: Optional[str] = None
    routing: Optional[RoutingDecision] = None
    independent_verification: Optional[IndependentVerificationSummary] = None
    measurements: dict[str, Any] = Field(default_factory=dict)


class CanonicalEventEnvelope(BaseModel):
    schema_version: int = 1
    event_id: str
    seq: int
    incident_id: str
    turn_id: Optional[str] = None
    revision: int
    ts: str
    type: EventType
    payload: dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Action Proposal, Approval Challenge, Operation Ledger, Receipts
# ---------------------------------------------------------------------------

def canonical_json_dumps(obj: Any) -> str:
    """Deterministic canonical JSON serialization (sorted keys, no whitespace)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, default=str)


def compute_canonical_action_hash(
    *,
    tenant_id: str,
    actor_id: str,
    session_id: str,
    incident_id: str,
    incident_revision: int,
    action_revision: int,
    evidence_ref: str,
    action_kind: str,
    canonical_payload: dict[str, Any],
    expires_at: str,
) -> str:
    envelope = {
        "tenant_id": tenant_id,
        "actor_id": actor_id,
        "session_id": session_id,
        "incident_id": incident_id,
        "incident_revision": incident_revision,
        "action_revision": action_revision,
        "evidence_ref": evidence_ref,
        "action_kind": action_kind,
        "canonical_payload": canonical_payload,
        "expires_at": expires_at,
    }
    return hashlib.sha256(canonical_json_dumps(envelope).encode("utf-8")).hexdigest()


class ProposalCreateRequest(BaseModel):
    action_kind: ActionKind = ActionKind.COMPOSITE_REMEDIATION
    severity: Severity = Severity.P2
    assignee: str = Field(..., min_length=1, max_length=128)
    owner_team: str = Field(default="team-payments", max_length=64)
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=3, max_length=2000)
    target_repo: str = Field(..., min_length=3, max_length=128)
    target_jira_project: str = Field(..., min_length=1, max_length=32)
    fixed_artifact_id: Literal["fixed"] = "fixed"
    reviewed_patch_files: dict[str, str] = Field(default_factory=dict)
    artifact_digest: Optional[str] = Field(default=None, max_length=128)
    expected_incident_revision: int


class ProposalRecord(BaseModel):
    proposal_id: str
    incident_id: str
    tenant_id: str
    actor_id: str
    session_id: str
    incident_revision: int
    action_revision: int
    evidence_ref: str
    action_kind: ActionKind
    canonical_payload: dict[str, Any]
    canonical_hash: str
    challenge_id: str
    challenge_hash: str
    readback_text: str
    expires_at: str
    status: Literal["pending", "approved", "rejected", "edited", "expired", "superseded"] = "pending"
    created_at: str
    superseded_by: Optional[str] = None


class ProposalDecisionRequest(BaseModel):
    decision: Literal["approve", "reject", "edit"]
    challenge_id: str = Field(..., min_length=4, max_length=128)
    expected_incident_revision: int
    expected_action_revision: int
    expected_hash: str = Field(..., min_length=16, max_length=128)
    client_request_id: str = Field(..., min_length=4, max_length=128)
    confirmation_phrase: Optional[str] = Field(default=None, max_length=256)
    edits: Optional[dict[str, Any]] = None
    reason: Optional[str] = Field(default=None, max_length=500)


class ReceiptRecord(BaseModel):
    receipt_id: str
    effect_key: str
    provider: Literal["github_issue", "jira_ticket", "github_pr", "sandbox_stage"]
    external_id: str
    external_url: str
    payload_digest: str
    request_marker: str
    observed_at: str
    verified_via_get: bool = False
    status: EffectStatus
    error: Optional[str] = None


class OperationRecord(BaseModel):
    operation_id: str
    proposal_id: str
    incident_id: str
    tenant_id: str
    approval_id: str
    request_marker: str
    status: OperationStatus
    attempts: int = 0
    effects: dict[str, EffectStatus] = Field(default_factory=dict)
    receipts: list[ReceiptRecord] = Field(default_factory=list)
    created_at: str
    updated_at: str
    last_error: Optional[str] = None


class VerifyCloseRequest(BaseModel):
    operation_id: str = Field(..., min_length=4, max_length=128)
    artifact_id: Literal["fixed"] = "fixed"
    baseline_input: Optional[SandboxTransferRequest] = None
    fresh_idempotency_key: Optional[str] = Field(default=None, max_length=128)
    expected_incident_revision: Optional[int] = None
