/**
 * Frozen TypeScript contracts mirroring causecall/contracts.py.
 * Do not diverge from backend schemas without Lead review.
 */

export type Severity = 'P1' | 'P2' | 'P3' | 'P4';

export type IncidentStatus =
  | 'DETECTED'
  | 'INVESTIGATING'
  | 'NEEDS_EVIDENCE'
  | 'ROOT_CAUSE_VERIFIED'
  | 'ACTION_PROPOSED'
  | 'AWAITING_APPROVAL'
  | 'EXECUTING'
  | 'REMEDIATION_STAGED'
  | 'VERIFYING'
  | 'RESOLVED'
  | 'FAILED'
  | 'REOPENED';

export type ArtifactKind =
  | 'evidence_card'
  | 'log_excerpt'
  | 'code_diff'
  | 'runbook'
  | 'action_preview'
  | 'external_receipt'
  | 'regression_result'
  | 'timeline';

export type ActionKind =
  | 'create_github_issue'
  | 'create_jira_ticket'
  | 'create_remediation_pr'
  | 'stage_fixed_artifact'
  | 'composite_remediation';

export type EffectStatus = 'PENDING' | 'IN_FLIGHT' | 'VERIFIED' | 'UNKNOWN' | 'FAILED' | 'SKIPPED';
export type OperationStatus = 'RESERVED' | 'EXECUTING' | 'COMPLETED' | 'PARTIAL' | 'UNKNOWN' | 'FAILED';

export type VoiceState =
  | 'ready'
  | 'requesting_mic'
  | 'connecting'
  | 'listening'
  | 'investigating'
  | 'speaking'
  | 'awaiting_approval'
  | 'reconnecting'
  | 'error'
  | 'quota_exhausted'
  | 'stopped'
  | 'unavailable';

export interface DemoSessionInfo {
  session_id: string;
  tenant_id: string;
  actor_id: string;
  role: 'visitor' | 'reviewer' | 'guest_readonly';
  scopes: string[];
  csrf_token: string;
  expires_at: string;
  idle_expires_at?: string;
  quota_turns_remaining: number;
  quota_voice_seconds_remaining: number;
  tool_calls_used?: number;
  tool_calls_limit?: number;
  verification_calls_reserved?: number;
  argon_calls_used?: number;
  argon_calls_limit?: number;
  attachments_count?: number;
  attachments_total_bytes?: number;
}

export interface RoutingDecision {
  route: 'direct' | 'routine' | 'complex';
  technical_complexity: 'low' | 'medium' | 'high';
  evidence_uncertainty: 'low' | 'medium' | 'high';
  action_risk: 'none' | 'low' | 'high';
  model: string;
  specialists: string[];
  trigger_goldfish: boolean;
  rationale: string;
}

export interface IndependentVerificationSummary {
  invoked: boolean;
  status: 'skipped' | 'agreed' | 'disputed' | 'blocked_budget' | 'unavailable' | 'clarification_needed';
  model?: string;
  agreed?: boolean;
  findings: string[];
  disagreements: string[];
  clarification_question?: string;
  argon_calls_used: number;
  latency_ms?: number;
}

export interface SandboxTransferRequest {
  amount_minor: number;
  transfer_type: 'same_day' | 'standard' | 'neft' | 'rtgs';
  tier: 'standard' | 'express';
  clock_case: 'early_morning_ist' | 'midday_ist' | 'after_cutoff_ist' | 'custom';
  clock_override_utc?: string;
  idempotency_key?: string;
  sender_account?: string;
  beneficiary_account?: string;
  artifact_id?: 'bad' | 'fixed';
}

export interface SandboxTransactionResult {
  ok: boolean;
  status: string;
  http_status: number;
  transfer_id: string;
  trace_id: string;
  amount_minor: number;
  fee_minor: number;
  currency: string;
  transfer_type: string;
  tier: string;
  artifact_id: string;
  runtime_sha: string;
  evaluated_clock_utc: string;
  evaluated_clock_ist: string;
  error_code?: string;
  error_message?: string;
  culprit_file?: string;
  culprit_line?: number;
  log_ids: string[];
  incident_id?: string;
  deduplicated?: boolean;
}

export interface SandboxRegressionResult {
  passed: boolean;
  artifact_id: string;
  runtime_sha: string;
  pytest_passed: boolean;
  pytest_summary: string;
  before_outcome: Record<string, any>;
  after_outcome: Record<string, any>;
  same_input_verified: boolean;
  trace_id: string;
  ledger_record: Record<string, any>;
  verified_at: string;
}

export interface TypedArtifact {
  artifact_id: string;
  kind: ArtifactKind;
  title: string;
  summary: string;
  data: Record<string, any>;
  verification_level?: string;
  provenance_key?: string;
  revision: number;
  created_at: string;
}

export interface IncidentRecord {
  incident_id: string;
  tenant_id: string;
  actor_id: string;
  trace_id: string;
  transfer_id?: string;
  bad_sha: string;
  fixed_sha?: string;
  active_artifact_id: 'bad' | 'fixed';
  status: IncidentStatus;
  revision: number;
  severity: Severity;
  ticket_class?: string;
  owner_team: string;
  owner_assignee?: string;
  title: string;
  description: string;
  signature: string;
  culprit_files: string[];
  policy_action?: string;
  trust_score?: number;
  verified_report_ref?: string;
  last_transaction?: Record<string, any>;
  detected_at: string;
  updated_at: string;
  resolved_at?: string;
}

export interface CanonicalEventEnvelope {
  schema_version: number;
  event_id: string;
  seq: number;
  incident_id: string;
  turn_id?: string;
  revision: number;
  ts: string;
  type: string;
  payload: Record<string, any>;
}

export interface ProposalRecord {
  proposal_id: string;
  incident_id: string;
  tenant_id: string;
  actor_id: string;
  session_id: string;
  incident_revision: number;
  action_revision: number;
  evidence_ref: string;
  action_kind: ActionKind;
  canonical_payload: Record<string, any>;
  canonical_hash: string;
  challenge_id: string;
  challenge_hash: string;
  readback_text: string;
  expires_at: string;
  status: 'pending' | 'approved' | 'rejected' | 'edited' | 'expired' | 'superseded';
  created_at: string;
  superseded_by?: string;
}

export interface ReceiptRecord {
  receipt_id: string;
  effect_key: string;
  provider: 'github_issue' | 'jira_ticket' | 'github_pr' | 'sandbox_stage';
  external_id: string;
  external_url: string;
  payload_digest: string;
  request_marker: string;
  observed_at: string;
  verified_via_get: boolean;
  status: EffectStatus;
  error?: string;
}

export interface OperationRecord {
  operation_id: string;
  proposal_id: string;
  incident_id: string;
  tenant_id: string;
  approval_id: string;
  request_marker: string;
  status: OperationStatus;
  attempts: number;
  effects: Record<string, EffectStatus>;
  receipts: ReceiptRecord[];
  created_at: string;
  updated_at: string;
  last_error?: string;
}
