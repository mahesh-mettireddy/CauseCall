import React, { useEffect, useState } from 'react';
import {
  DemoSessionInfo,
  IncidentRecord,
  OperationRecord,
  ProposalRecord,
  SandboxRegressionResult,
} from '../contracts';
import {
  CauseCallApiError,
  exportIncidentReport,
  getProposalDiff,
  ProposalDiffResponse,
  reconcileOperation,
  submitProposalDecision,
  verifyIncidentClose,
} from '../api';
import {
  AlertTriangle,
  CheckCheck,
  CheckCircle2,
  ChevronRight,
  Clock,
  Download,
  Edit3,
  ExternalLink,
  FileText,
  FlaskConical,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Volume2,
  VolumeX,
  XCircle,
  XOctagon,
} from 'lucide-react';

interface ApprovalCardProps {
  incident: IncidentRecord;
  proposal: ProposalRecord | null;
  operation: OperationRecord | null;
  verifications: SandboxRegressionResult[];
  session: DemoSessionInfo | null;
  voiceFeedback?: {
    accepted: boolean;
    intent: string;
    reason: string;
    transcript: string;
  } | null;
  onUpdated: () => Promise<void> | void;
  onOpenSessionModal: () => void;
  onOpenAuditDrawer?: () => void;
}

const ACTION_KIND_LABELS: Record<string, { title: string; effect: string }> = {
  stage_fixed_artifact: {
    title: 'Stage Fixed Sandbox Artifact',
    effect: 'Stages the reviewed fixed transfer module inside your isolated tenant sandbox for same-input verification.',
  },
  composite_remediation: {
    title: 'Composite Governed Remediation',
    effect: 'Creates linked tracking artifacts and stages the fixed sandbox artifact for before/after regression proof.',
  },
  create_github_issue: {
    title: 'Create GitHub Tracking Issue',
    effect: 'Opens a redacted GitHub issue linked to the verified root-cause evidence.',
  },
  create_jira_ticket: {
    title: 'Open Jira Incident Ticket',
    effect: 'Creates a redacted Jira ticket assigned to the owning engineering team.',
  },
  create_remediation_pr: {
    title: 'Open Remediation Pull Request',
    effect: 'Opens a pull request referencing the verified patch diff for engineer review.',
  },
};

function safeHref(url?: string): string | null {
  if (!url) return null;
  return /^https?:\/\//i.test(url.trim()) ? url.trim() : null;
}

function summarizeOutcome(outcome?: Record<string, any> | null) {
  const o = outcome || {};
  const amountMinor = typeof o.amount_minor === 'number' ? o.amount_minor : null;
  const feeMinor = typeof o.fee_minor === 'number' ? o.fee_minor : null;
  return {
    ok: Boolean(o.ok),
    status: String(o.status || (o.ok ? 'COMPLETED' : 'FAILED')),
    httpStatus: o.http_status !== undefined ? `HTTP ${o.http_status}` : '—',
    artifact: String(o.artifact_id || '—'),
    sha: typeof o.runtime_sha === 'string' ? o.runtime_sha.slice(0, 10) : '—',
    error: o.error_code ? `${o.error_code}${o.error_message ? `: ${o.error_message}` : ''}` : 'None',
    fee: feeMinor !== null ? `₹${(feeMinor / 100).toFixed(2)}` : '—',
    amount: amountMinor !== null ? `₹${(amountMinor / 100).toFixed(2)}` : '—',
    clock: String(o.evaluated_clock_ist || o.evaluated_clock_utc || '—'),
  };
}

export const ApprovalCard: React.FC<ApprovalCardProps> = ({
  incident,
  proposal,
  operation,
  verifications,
  session,
  voiceFeedback,
  onUpdated,
  onOpenSessionModal,
  onOpenAuditDrawer,
}) => {
  const [editMode, setEditMode] = useState(false);
  const [editTitle, setEditTitle] = useState('');
  const [editDescription, setEditDescription] = useState('');
  const [editAssignee, setEditAssignee] = useState('');
  const [editSeverity, setEditSeverity] = useState<'P1' | 'P2' | 'P3' | 'P4'>('P2');
  const [rejectReason, setRejectReason] = useState('');
  const [showRejectInput, setShowRejectInput] = useState(false);
  const [confirmationPhrase, setConfirmationPhrase] = useState('');
  const [busy, setBusy] = useState(false);
  const [exportingReport, setExportingReport] = useState(false);
  const [exportNotice, setExportNotice] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [speakingReadback, setSpeakingReadback] = useState(false);
  const [proposalDiff, setProposalDiff] = useState<ProposalDiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState<string | null>(null);
  const [diffRetryTick, setDiffRetryTick] = useState(0);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const payload = proposal?.canonical_payload || {};
  useEffect(() => {
    if (!proposal) return;
    setEditTitle(String(payload.title || incident.title || ''));
    setEditDescription(String(payload.description || incident.description || ''));
    setEditAssignee(String(payload.assignee || incident.owner_assignee || 'oncall-sre'));
    const sev = String(payload.severity || incident.severity || 'P2');
    setEditSeverity((['P1', 'P2', 'P3', 'P4'].includes(sev) ? sev : 'P2') as 'P1' | 'P2' | 'P3' | 'P4');
    setEditMode(false);
    setShowRejectInput(false);
    setConfirmationPhrase('');
    setError(null);
  }, [proposal?.proposal_id, proposal?.action_revision]);

  useEffect(() => {
    return () => {
      if (typeof window !== 'undefined' && window.speechSynthesis) {
        window.speechSynthesis.cancel();
      }
    };
  }, []);

  useEffect(() => {
    if (proposal?.status !== 'pending') return;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 5000);
    return () => window.clearInterval(id);
  }, [proposal?.proposal_id, proposal?.status]);

  useEffect(() => {
    if (!proposal?.proposal_id) {
      setProposalDiff(null);
      setDiffError(null);
      return;
    }
    let cancelled = false;
    setDiffLoading(true);
    setDiffError(null);
    getProposalDiff(proposal.proposal_id)
      .then((res) => {
        if (!cancelled) setProposalDiff(res);
      })
      .catch((err) => {
        if (!cancelled) setDiffError(err instanceof Error ? err.message : 'Unable to load remediation diff');
      })
      .finally(() => {
        if (!cancelled) setDiffLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [proposal?.proposal_id, proposal?.action_revision, diffRetryTick]);

  const isGuest = !session || session.role === 'guest_readonly';
  const isExpired = proposal ? Date.parse(proposal.expires_at) <= nowMs : false;
  const isPending = proposal?.status === 'pending' && !isExpired;
  const latestVerification = verifications.length > 0 ? verifications[verifications.length - 1] : null;
  const actionMeta = proposal ? ACTION_KIND_LABELS[proposal.action_kind] : undefined;

  const toggleReadbackSpeech = () => {
    if (!proposal?.readback_text || !window.speechSynthesis) return;
    if (speakingReadback) {
      window.speechSynthesis.cancel();
      setSpeakingReadback(false);
      return;
    }
    window.speechSynthesis.cancel();
    const utt = new SpeechSynthesisUtterance(proposal.readback_text);
    utt.rate = 1.0;
    utt.onend = () => setSpeakingReadback(false);
    utt.onerror = () => setSpeakingReadback(false);
    setSpeakingReadback(true);
    window.speechSynthesis.speak(utt);
  };

  const handleDecision = async (decision: 'approve' | 'reject' | 'edit') => {
    if (!proposal) return;
    setBusy(true);
    setError(null);
    try {
      await submitProposalDecision(proposal.proposal_id, {
        decision,
        challenge_id: proposal.challenge_id,
        expected_incident_revision: proposal.incident_revision,
        expected_action_revision: proposal.action_revision,
        expected_hash: proposal.canonical_hash,
        client_request_id:
          typeof crypto !== 'undefined' && crypto.randomUUID
            ? crypto.randomUUID()
            : `dec-${Date.now()}-${Math.random().toString(16).slice(2)}`,
        confirmation_phrase:
          decision === 'approve'
            ? confirmationPhrase.trim() || `Confirm challenge ${proposal.challenge_id}`
            : undefined,
        edits:
          decision === 'edit'
            ? {
                title: editTitle.trim(),
                description: editDescription.trim(),
                assignee: editAssignee.trim(),
                severity: editSeverity,
              }
            : undefined,
        reason: decision === 'reject' ? rejectReason.trim() || 'Rejected by operator' : undefined,
      });
      await onUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Decision request failed');
      if (err instanceof CauseCallApiError && (err.status === 409 || err.status === 408)) {
        try {
          await onUpdated();
        } catch {
          // ignore secondary refresh failure
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const handleReconcile = async () => {
    if (!operation) return;
    setBusy(true);
    setError(null);
    try {
      await reconcileOperation(operation.operation_id);
      await onUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Reconciliation failed');
    } finally {
      setBusy(false);
    }
  };

  const handleVerifyAndClose = async () => {
    if (!operation) return;
    setBusy(true);
    setError(null);
    try {
      await verifyIncidentClose(incident.incident_id, {
        operation_id: operation.operation_id,
        artifact_id: 'fixed',
        fresh_idempotency_key: `verify-${Date.now()}`,
        expected_incident_revision: incident.revision,
      });
      await onUpdated();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Regression verification failed');
      try {
        await onUpdated();
      } catch {
        // ignore secondary refresh failure
      }
    } finally {
      setBusy(false);
    }
  };

  const handleExportRedactedReport = async () => {
    setExportingReport(true);
    setExportNotice(null);
    setError(null);
    try {
      const exported = await exportIncidentReport(incident.incident_id, true);
      const jsonText = JSON.stringify(exported, null, 2);
      const blob = new Blob([jsonText], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${incident.incident_id}-verified-report.json`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setExportNotice(
        exported.gcs_export?.exported && exported.gcs_export.uri
          ? `Redacted report exported & archived to ${exported.gcs_export.uri}`
          : 'Redacted report downloaded (JSON).'
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Report export failed');
    } finally {
      setExportingReport(false);
    }
  };

  if (!proposal && !operation && !latestVerification) {
    return null;
  }

  const before = summarizeOutcome(latestVerification?.before_outcome);
  const after = summarizeOutcome(latestVerification?.after_outcome);
  const isVerifiedResolved =
    incident.status === 'RESOLVED' &&
    Boolean(latestVerification?.passed) &&
    Boolean(latestVerification?.same_input_verified);

  return (
    <section
      aria-label="Governed Remediation and Verification"
      className="rounded-2xl border border-[var(--cc-border-strong)] bg-[var(--cc-surface)] p-4 sm:p-5 space-y-5 shadow-[var(--cc-shadow-sm)]"
    >
      {error && (
        <div
          role="alert"
          className="p-3 rounded-xl bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)] flex items-center justify-between gap-2"
        >
          <span>{error}</span>
          <button
            type="button"
            onClick={() => setError(null)}
            className="shrink-0 px-2 py-0.5 rounded bg-[var(--cc-surface)] border border-[var(--cc-danger-border)] text-[11px] font-medium"
          >
            Dismiss
          </button>
        </div>
      )}

      {/* Structured Approval Proposal Presentation */}
      {proposal && (
        <div className="space-y-4">
          <div className="flex flex-wrap items-start justify-between gap-3 border-b border-[var(--cc-border)] pb-3.5">
            <div className="space-y-1">
              <div className="flex items-center gap-2 flex-wrap">
                <ShieldCheck className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                <span className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-accent-fg)]">
                  Proposed Correction
                </span>
                <span className="font-mono text-[11px] px-2 py-0.5 rounded-md bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)]">
                  {proposal.challenge_id}
                </span>
              </div>
              <h3 className="text-base font-semibold text-[var(--cc-text)]">
                {actionMeta?.title || proposal.action_kind}
              </h3>
            </div>

            <div className="flex items-center gap-2 flex-wrap">
              <span
                className={`inline-flex items-center gap-1.5 text-xs font-mono font-semibold px-2.5 py-1 rounded-md border ${
                  proposal.status === 'approved'
                    ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                    : proposal.status === 'pending' && !isExpired
                      ? 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]'
                      : 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]'
                }`}
              >
                {proposal.status === 'approved' ? (
                  <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
                ) : (
                  <Clock className="w-3.5 h-3.5" aria-hidden="true" />
                )}
                <span>
                  {isExpired && proposal.status === 'pending' ? 'EXPIRED' : proposal.status.toUpperCase()}
                </span>
              </span>
              <span className="text-[11px] font-mono text-[var(--cc-text-muted)]">
                rev {proposal.incident_revision}.{proposal.action_revision}
              </span>
            </div>
          </div>

          {/* Structured 6-Part Governance Breakdown */}
          <dl className="grid grid-cols-1 md:grid-cols-2 gap-3 text-xs">
            <div className="p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] space-y-1">
              <dt className="font-semibold text-[var(--cc-text-muted)] uppercase tracking-wider text-[10px]">
                Proposed Action &amp; Reason
              </dt>
              <dd className="text-[var(--cc-text)] leading-relaxed">
                <span className="font-medium block">{String(payload.title || incident.title)}</span>
                <span className="text-[var(--cc-text-secondary)] block mt-1">
                  {String(payload.description || incident.description)}
                </span>
              </dd>
            </div>

            <div className="p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] space-y-1">
              <dt className="font-semibold text-[var(--cc-text-muted)] uppercase tracking-wider text-[10px]">
                Scope &amp; Affected Resources
              </dt>
              <dd className="text-[var(--cc-text-secondary)] space-y-1">
                <div>
                  Repo / Jira:{' '}
                  <span className="font-mono text-[var(--cc-text)]">
                    {String(payload.target_repo || 'sandbox-only')} / {String(payload.target_jira_project || '—')}
                  </span>
                </div>
                <div>
                  Severity &amp; Assignee:{' '}
                  <span className="font-mono text-[var(--cc-text)]">
                    {String(payload.severity || incident.severity)} · {String(payload.assignee || 'oncall-sre')}
                  </span>
                </div>
                <div>
                  Evidence Ref:{' '}
                  <span className="font-mono text-[var(--cc-accent-fg)]">{proposal.evidence_ref}</span>
                </div>
              </dd>
            </div>

            <div className="p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] space-y-1">
              <dt className="font-semibold text-[var(--cc-text-muted)] uppercase tracking-wider text-[10px]">
                Expected Effect
              </dt>
              <dd className="text-[var(--cc-text-secondary)] leading-relaxed">
                {actionMeta?.effect || 'Executes reviewed remediation inside configured scope.'}
              </dd>
            </div>

            <div className="p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] space-y-1">
              <dt className="font-semibold text-[var(--cc-text-muted)] uppercase tracking-wider text-[10px]">
                Approval Requirements
              </dt>
              <dd className="text-[var(--cc-text-secondary)] leading-relaxed">
                Explicit on-screen operator approval required against SHA-256 digest{' '}
                <code className="text-[var(--cc-text)]">{proposal.canonical_hash.slice(0, 12)}…</code> (expires{' '}
                {new Date(proposal.expires_at).toLocaleTimeString()}). Voice alone never authorizes execution.
              </dd>
            </div>
          </dl>

          {/* Canonical Readback (Non-LLM) */}
          <div className="rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-accent-border)] p-3 space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-[11px] font-semibold uppercase tracking-wider text-[var(--cc-accent-fg)]">
                Canonical Readback Summary
              </span>
              {typeof window !== 'undefined' && 'speechSynthesis' in window && (
                <button
                  type="button"
                  onClick={toggleReadbackSpeech}
                  className="min-h-[34px] inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium"
                >
                  {speakingReadback ? (
                    <>
                      <VolumeX className="w-3.5 h-3.5 text-[var(--cc-danger-fg)]" aria-hidden="true" />
                      Stop Readback
                    </>
                  ) : (
                    <>
                      <Volume2 className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                      Speak Readback
                    </>
                  )}
                </button>
              )}
            </div>
            <p className="text-xs font-mono text-[var(--cc-text-secondary)] leading-relaxed">
              {proposal.readback_text}
            </p>
          </div>

          {/* Genuine Before/After Remediation Diff */}
          <div className="p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
              <span className="font-semibold uppercase tracking-wider text-[var(--cc-text-muted)]">
                Reviewed Patch Diff (rev {proposal.action_revision})
              </span>
              {proposalDiff?.artifact_digest && (
                <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">
                  digest {proposalDiff.artifact_digest.slice(0, 12)}
                </span>
              )}
            </div>
            {diffLoading ? (
              <div className="text-xs text-[var(--cc-text-muted)]">Loading reviewed patch diff…</div>
            ) : diffError ? (
              <div className="text-xs text-[var(--cc-warning-fg)] flex items-center justify-between gap-2">
                <span>{diffError}</span>
                <button
                  type="button"
                  onClick={() => setDiffRetryTick((t) => t + 1)}
                  className="px-2 py-1 rounded bg-[var(--cc-surface)] border border-[var(--cc-border)] text-[var(--cc-text)] text-[11px] font-medium"
                >
                  Retry
                </button>
              </div>
            ) : proposalDiff?.available && proposalDiff.files.length > 0 ? (
              <div className="space-y-2">
                {proposalDiff.files.map((f) => (
                  <details key={f.path} className="rounded-lg border border-[var(--cc-border)] bg-[var(--cc-code-bg)] overflow-hidden">
                    <summary className="px-3 py-1.5 text-[11px] font-mono flex flex-wrap items-center justify-between gap-2 cursor-pointer bg-[var(--cc-surface)] text-[var(--cc-text)]">
                      <span>{f.path}</span>
                      <span className="text-[var(--cc-text-muted)]">
                        {f.source_version} → {f.target_version} · +{f.additions} / -{f.deletions}
                      </span>
                    </summary>
                    <pre className="p-2.5 text-[11px] font-mono leading-relaxed overflow-x-auto max-h-56">
                      {f.unified_diff.split('\n').map((line, i) => (
                        <div
                          key={i}
                          className={
                            line.startsWith('+') && !line.startsWith('+++')
                              ? 'text-[var(--cc-success-fg)]'
                              : line.startsWith('-') && !line.startsWith('---')
                                ? 'text-[var(--cc-danger-fg)]'
                                : line.startsWith('@@')
                                  ? 'text-[var(--cc-accent-fg)]'
                                  : 'text-[var(--cc-text-secondary)]'
                          }
                        >
                          {line}
                        </div>
                      ))}
                    </pre>
                  </details>
                ))}
              </div>
            ) : (
              <div className="text-xs text-[var(--cc-text-secondary)]">
                {proposalDiff?.reason || 'No file patch diff attached to this proposal.'}
              </div>
            )}
          </div>

          {voiceFeedback && (
            <div
              role="status"
              aria-live="polite"
              className={`p-3 rounded-xl border text-xs flex items-start gap-2 ${
                voiceFeedback.accepted
                  ? 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)] text-[var(--cc-success-fg)]'
                  : 'bg-[var(--cc-warning-soft)] border-[var(--cc-warning-border)] text-[var(--cc-warning-fg)]'
              }`}
            >
              {voiceFeedback.accepted ? (
                <CheckCircle2 className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
              ) : (
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
              )}
              <div>
                <div className="font-semibold">
                  {voiceFeedback.accepted
                    ? 'Voice Confirmation Noted — Click Approve & Execute Below'
                    : voiceFeedback.intent === 'reject'
                      ? 'Voice Rejection Noted — Click Reject Below to Confirm'
                      : 'Voice Input Needs Clarification'}
                  {voiceFeedback.transcript ? `: "${voiceFeedback.transcript}"` : ''}
                </div>
                <div className="text-[var(--cc-text-secondary)] mt-0.5">{voiceFeedback.reason}</div>
              </div>
            </div>
          )}

          {isGuest && isPending && (
            <div className="p-3 rounded-xl bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] text-xs text-[var(--cc-warning-fg)] flex flex-wrap items-center justify-between gap-2">
              <span>Guest read-only sessions cannot approve or execute mutations.</span>
              <button
                type="button"
                onClick={onOpenSessionModal}
                className="min-h-[36px] px-3 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold"
              >
                Switch to Active Session
              </button>
            </div>
          )}

          {/* Edit Proposal Drawer */}
          {editMode && isPending && (
            <div className="space-y-3 p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-warning-border)]">
              <div className="text-xs text-[var(--cc-warning-fg)] flex items-center gap-1.5 font-medium">
                <AlertTriangle className="w-4 h-4 shrink-0" aria-hidden="true" />
                Editing invalidates proposal {proposal.proposal_id} and issues a fresh challenge digest.
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label htmlFor="edit-prop-title" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                    Title
                  </label>
                  <input
                    id="edit-prop-title"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                    className="w-full min-h-[40px] px-2.5 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                  />
                </div>
                <div>
                  <label htmlFor="edit-prop-assignee" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                    Assignee
                  </label>
                  <input
                    id="edit-prop-assignee"
                    value={editAssignee}
                    onChange={(e) => setEditAssignee(e.target.value)}
                    className="w-full min-h-[40px] px-2.5 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="edit-prop-sev" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                  Severity
                </label>
                <select
                  id="edit-prop-sev"
                  value={editSeverity}
                  onChange={(e) => setEditSeverity(e.target.value as 'P1' | 'P2' | 'P3' | 'P4')}
                  className="min-h-[40px] px-2.5 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                >
                  <option value="P1">P1</option>
                  <option value="P2">P2</option>
                  <option value="P3">P3</option>
                  <option value="P4">P4</option>
                </select>
              </div>
              <div>
                <label htmlFor="edit-prop-desc" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                  Description
                </label>
                <textarea
                  id="edit-prop-desc"
                  rows={2}
                  value={editDescription}
                  onChange={(e) => setEditDescription(e.target.value)}
                  className="w-full p-2 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                />
              </div>
              <div className="flex flex-wrap gap-2 justify-end">
                <button
                  type="button"
                  onClick={() => setEditMode(false)}
                  className="min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-[var(--cc-text-secondary)] text-xs"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => handleDecision('edit')}
                  className="min-h-[40px] px-4 py-1.5 rounded-lg bg-[var(--cc-warning)] hover:opacity-95 text-slate-950 font-semibold text-xs disabled:opacity-50"
                >
                  Save Edit &amp; Invalidate Prior Proposal
                </button>
              </div>
            </div>
          )}

          {showRejectInput && isPending && (
            <div className="space-y-2.5 p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-danger-border)]">
              <label htmlFor="reject-reason-input" className="block text-xs font-medium text-[var(--cc-text)]">
                Rejection Reason
              </label>
              <input
                id="reject-reason-input"
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                placeholder="Reason for rejecting this action proposal…"
                className="w-full min-h-[40px] px-2.5 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
              />
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setShowRejectInput(false)}
                  className="min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-[var(--cc-text-secondary)] text-xs"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => handleDecision('reject')}
                  className="min-h-[40px] px-4 py-1.5 rounded-lg bg-[#DC2626] hover:bg-red-700 text-white font-semibold text-xs disabled:opacity-50"
                >
                  Confirm Rejection
                </button>
              </div>
            </div>
          )}

          {/* Visually Distinct Approval Actions */}
          {isPending && !editMode && !showRejectInput && (
            <div className="space-y-3 pt-1">
              <details className="rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] px-3 py-2">
                <summary className="cursor-pointer text-xs text-[var(--cc-text-muted)] select-none">
                  Optional Confirmation Phrase override
                </summary>
                <div className="pt-2">
                  <label htmlFor="confirm-phrase-input" className="block text-xs text-[var(--cc-text-muted)] mb-1">
                    Confirmation Phrase (defaults cleanly to exact challenge match on click)
                  </label>
                  <input
                    id="confirm-phrase-input"
                    value={confirmationPhrase}
                    onChange={(e) => setConfirmationPhrase(e.target.value)}
                    placeholder={`Confirm challenge ${proposal.challenge_id}`}
                    className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs font-mono text-[var(--cc-text)]"
                  />
                </div>
              </details>

              <div className="flex flex-wrap items-center gap-2.5">
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => handleDecision('approve')}
                  className="flex-1 min-h-[44px] inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl bg-[#15803D] hover:bg-[#166534] text-white font-semibold text-xs transition-colors disabled:opacity-40 shadow-[var(--cc-shadow-sm)]"
                >
                  <CheckCheck className="w-4 h-4" aria-hidden="true" />
                  <span>{busy ? 'Executing…' : 'Approve & Execute Action'}</span>
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => setEditMode(true)}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium disabled:opacity-40"
                >
                  <Edit3 className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                  <span>Edit</span>
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => setShowRejectInput(true)}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[var(--cc-danger-soft)] hover:opacity-90 text-[var(--cc-danger-fg)] border border-[var(--cc-danger-border)] text-xs font-semibold disabled:opacity-40"
                >
                  <XOctagon className="w-4 h-4" aria-hidden="true" />
                  <span>Reject</span>
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Operation Receipts & Verify Trigger */}
      {operation && (
        <div className="pt-4 border-t border-[var(--cc-border)] space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldAlert className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              <span className="text-xs font-semibold text-[var(--cc-text)]">
                Operation Receipt Ledger ({operation.operation_id})
              </span>
            </div>
            <span
              className={`text-[11px] font-mono font-semibold px-2.5 py-0.5 rounded-md border ${
                operation.status === 'COMPLETED'
                  ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                  : operation.status === 'UNKNOWN' || operation.status === 'PARTIAL'
                    ? 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]'
                    : 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]'
              }`}
            >
              {operation.status} · {operation.attempts} attempt(s)
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
            {Object.entries(operation.effects || {}).map(([effKey, effStatus]) => (
              <div key={effKey} className="p-2.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                <div className="text-[11px] text-[var(--cc-text-muted)] truncate">{effKey}</div>
                <div className="font-mono font-semibold text-[var(--cc-text)] mt-0.5">{effStatus}</div>
              </div>
            ))}
          </div>

          {operation.receipts && operation.receipts.length > 0 && (
            <div className="space-y-1.5">
              {operation.receipts.map((rec) => {
                const url = safeHref(rec.external_url);
                return (
                  <div
                    key={rec.receipt_id}
                    className="flex flex-wrap items-center justify-between gap-2 text-xs bg-[var(--cc-surface-alt)] px-3 py-2 rounded-lg border border-[var(--cc-border)]"
                  >
                    <div className="flex items-center gap-2 font-mono">
                      <CheckCircle2
                        className={`w-3.5 h-3.5 ${
                          rec.verified_via_get ? 'text-[var(--cc-success-fg)]' : 'text-[var(--cc-warning-fg)]'
                        }`}
                        aria-hidden="true"
                      />
                      <span className="text-[var(--cc-text)]">{rec.provider}</span>
                      <span className="text-[var(--cc-text-secondary)]">{rec.external_id}</span>
                      <span className="text-[11px] text-[var(--cc-text-muted)]">
                        ({rec.verified_via_get ? 'GET verified' : rec.status})
                      </span>
                    </div>
                    {url && (
                      <a
                        href={url}
                        target="_blank"
                        rel="noreferrer noopener"
                        className="inline-flex items-center gap-1 text-[var(--cc-accent-fg)] hover:underline underline-offset-2"
                      >
                        View <ExternalLink className="w-3 h-3" aria-hidden="true" />
                      </a>
                    )}
                  </div>
                );
              })}
            </div>
          )}

          {(operation.status === 'UNKNOWN' || operation.status === 'PARTIAL') && (
            <div className="p-3 rounded-xl bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--cc-warning-fg)]">
              <span>External outcome uncertain. Reconcile via readback before retrying.</span>
              <button
                type="button"
                disabled={busy || isGuest}
                onClick={handleReconcile}
                className="min-h-[38px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[var(--cc-warning)] text-slate-950 font-semibold disabled:opacity-50"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} aria-hidden="true" />
                Reconcile Status
              </button>
            </div>
          )}

          {incident.status !== 'RESOLVED' &&
            operation.status === 'COMPLETED' &&
            operation.effects?.sandbox_stage === 'VERIFIED' && (
            <div className="pt-2 flex flex-wrap items-center justify-between gap-3 rounded-xl bg-[var(--cc-accent-soft)] border border-[var(--cc-accent-border)] p-3">
              <span className="text-xs text-[var(--cc-text-secondary)]">
                Replay the identical failing transaction on the reviewed <code className="text-[var(--cc-accent-fg)]">fixed</code>{' '}
                artifact to verify resolution before closing:
              </span>
              <button
                type="button"
                disabled={busy || isGuest}
                onClick={handleVerifyAndClose}
                className="min-h-[44px] inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold text-xs disabled:opacity-40"
              >
                <FlaskConical className="w-4 h-4" aria-hidden="true" />
                Verify Fixed Artifact &amp; Close Incident
              </button>
            </div>
          )}
        </div>
      )}

      {/* Structured Before vs After Regression & Resolution Proof */}
      {latestVerification && (
        <div className="pt-4 border-t border-[var(--cc-border)] space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              {latestVerification.passed ? (
                <CheckCircle2 className="w-4 h-4 text-[var(--cc-success-fg)]" aria-hidden="true" />
              ) : (
                <XCircle className="w-4 h-4 text-[var(--cc-danger-fg)]" aria-hidden="true" />
              )}
              <span className="text-sm font-semibold text-[var(--cc-text)]">
                Before &amp; After Verification Comparison
              </span>
            </div>
            <span
              className={`text-[11px] font-mono font-semibold px-2.5 py-0.5 rounded-md border ${
                isVerifiedResolved
                  ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                  : latestVerification.passed
                    ? 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]'
                    : 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]'
              }`}
            >
              {isVerifiedResolved
                ? 'RESOLVED & VERIFIED'
                : latestVerification.passed
                  ? 'REGRESSION PASSED'
                  : 'VERIFICATION FAILED'}{' '}
              · {latestVerification.runtime_sha.slice(0, 10)}
            </span>
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
            {/* Before column */}
            <div className="p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-danger-border)] space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-mono font-semibold text-[var(--cc-danger-fg)]">
                  Before ({before.artifact})
                </span>
                <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)]">
                  {before.status} · {before.httpStatus}
                </span>
              </div>
              <dl className="space-y-1 text-[var(--cc-text-secondary)]">
                <div className="flex justify-between gap-2">
                  <dt className="text-[var(--cc-text-muted)]">Amount / Fee</dt>
                  <dd className="font-mono text-[var(--cc-text)]">
                    {before.amount} / {before.fee}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-[var(--cc-text-muted)]">Clock</dt>
                  <dd className="font-mono">{before.clock}</dd>
                </div>
                <div>
                  <dt className="text-[var(--cc-text-muted)]">Outcome</dt>
                  <dd className="font-mono text-[var(--cc-danger-fg)] mt-0.5">{before.error}</dd>
                </div>
              </dl>
            </div>

            {/* After column */}
            <div className="p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-success-border)] space-y-2">
              <div className="flex items-center justify-between">
                <span className="font-mono font-semibold text-[var(--cc-success-fg)]">
                  After ({after.artifact})
                </span>
                <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)]">
                  {after.status} · {after.httpStatus}
                </span>
              </div>
              <dl className="space-y-1 text-[var(--cc-text-secondary)]">
                <div className="flex justify-between gap-2">
                  <dt className="text-[var(--cc-text-muted)]">Amount / Fee</dt>
                  <dd className="font-mono text-[var(--cc-text)]">
                    {after.amount} / {after.fee}
                  </dd>
                </div>
                <div className="flex justify-between gap-2">
                  <dt className="text-[var(--cc-text-muted)]">Clock</dt>
                  <dd className="font-mono">{after.clock}</dd>
                </div>
                <div>
                  <dt className="text-[var(--cc-text-muted)]">Same-Input Replay</dt>
                  <dd
                    className={`font-mono mt-0.5 ${
                      latestVerification.same_input_verified
                        ? 'text-[var(--cc-success-fg)]'
                        : 'text-[var(--cc-danger-fg)]'
                    }`}
                  >
                    {latestVerification.same_input_verified ? 'Verified identical input passed' : 'Replay mismatch'}
                  </dd>
                </div>
              </dl>
            </div>
          </div>

          {/* Measured Resolution Telemetry (genuine timestamps & verification outcomes only) */}
          {isVerifiedResolved && (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
              <div className="p-2.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                <div className="text-[11px] text-[var(--cc-text-muted)]">End-to-End Duration</div>
                <div className="font-mono font-semibold text-[var(--cc-text)] mt-0.5">
                  {(() => {
                    const start = Date.parse(incident.detected_at);
                    const end = Date.parse(incident.resolved_at || latestVerification.verified_at);
                    if (Number.isNaN(start) || Number.isNaN(end) || end < start) return '—';
                    const sec = Math.round((end - start) / 1000);
                    return sec >= 60 ? `${Math.floor(sec / 60)}m ${sec % 60}s` : `${sec}s`;
                  })()}
                </div>
              </div>
              <div className="p-2.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                <div className="text-[11px] text-[var(--cc-text-muted)]">Regression Suite</div>
                <div
                  className={`font-mono font-semibold mt-0.5 ${
                    latestVerification.pytest_passed ? 'text-[var(--cc-success-fg)]' : 'text-[var(--cc-danger-fg)]'
                  }`}
                >
                  {latestVerification.pytest_passed ? 'Passed' : 'Failed'}
                </div>
              </div>
              <div className="p-2.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                <div className="text-[11px] text-[var(--cc-text-muted)]">Same-Input Replay</div>
                <div
                  className={`font-mono font-semibold mt-0.5 ${
                    latestVerification.same_input_verified
                      ? 'text-[var(--cc-success-fg)]'
                      : 'text-[var(--cc-danger-fg)]'
                  }`}
                >
                  {latestVerification.same_input_verified ? 'Verified' : 'Mismatch'}
                </div>
              </div>
              <div className="p-2.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                <div className="text-[11px] text-[var(--cc-text-muted)]">Execution Receipt</div>
                <div className="font-mono font-semibold text-[var(--cc-text)] mt-0.5">
                  {operation?.status || 'VERIFIED'}
                </div>
              </div>
            </div>
          )}

          {/* Regression Suite Proof + Report Export & Audit */}
          <div className="flex flex-wrap items-center justify-between gap-2 p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs">
            <div className="space-y-0.5 min-w-0">
              <div className="font-medium text-[var(--cc-text)]">
                Sandbox Regression Suite: {latestVerification.pytest_passed ? 'Passed' : 'Failed'}
              </div>
              <div className="font-mono text-[11px] text-[var(--cc-text-muted)] truncate">
                Trace {latestVerification.trace_id}
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                disabled={exportingReport}
                onClick={handleExportRedactedReport}
                className="min-h-[38px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-[var(--cc-text)] font-medium disabled:opacity-50"
              >
                <Download className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                <span>{exportingReport ? 'Exporting…' : 'Export Redacted Report'}</span>
              </button>
              {onOpenAuditDrawer && (
                <button
                  type="button"
                  onClick={onOpenAuditDrawer}
                  className="min-h-[38px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-[var(--cc-text)] font-medium"
                >
                  <FileText className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                  <span>Audit Evidence</span>
                </button>
              )}
            </div>
          </div>

          {exportNotice && (
            <div role="status" className="text-xs text-[var(--cc-success-fg)] bg-[var(--cc-success-soft)] border border-[var(--cc-success-border)] px-3 py-2 rounded-lg font-mono">
              {exportNotice}
            </div>
          )}

          {/* Progressive Disclosure for Technical Regression Details */}
          <details className="group rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface-alt)] px-3 py-2 text-xs">
            <summary className="cursor-pointer select-none inline-flex items-center gap-1.5 font-medium text-[var(--cc-text-secondary)] hover:text-[var(--cc-text)]">
              <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" aria-hidden="true" />
              <span>Inspect technical verification payload &amp; pytest output</span>
            </summary>
            <pre className="mt-2 p-2.5 rounded-lg bg-[var(--cc-code-bg)] border border-[var(--cc-border)] font-mono text-[11px] text-[var(--cc-text-secondary)] overflow-x-auto max-h-48 whitespace-pre-wrap">
              {latestVerification.pytest_summary}
              {'\n\n'}
              {JSON.stringify(
                {
                  before_outcome: latestVerification.before_outcome,
                  after_outcome: latestVerification.after_outcome,
                  ledger_record: latestVerification.ledger_record,
                },
                null,
                2
              )}
            </pre>
          </details>
        </div>
      )}
    </section>
  );
};
