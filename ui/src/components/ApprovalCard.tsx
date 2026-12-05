import React, { useEffect, useState } from 'react';
import {
  DemoSessionInfo,
  IncidentRecord,
  OperationRecord,
  ProposalRecord,
  SandboxRegressionResult,
} from '../contracts';
import {
  reconcileOperation,
  submitProposalDecision,
  verifyIncidentClose,
} from '../api';
import {
  AlertTriangle,
  CheckCheck,
  CheckCircle2,
  Clock,
  Edit3,
  ExternalLink,
  FlaskConical,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Volume2,
  VolumeX,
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
}

function safeHref(url?: string): string | null {
  if (!url) return null;
  return /^https?:\/\//i.test(url.trim()) ? url.trim() : null;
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
  const [error, setError] = useState<string | null>(null);
  const [speakingReadback, setSpeakingReadback] = useState(false);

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

  const isGuest = session?.role !== 'reviewer' && session?.role !== 'visitor';
  const isExpired = proposal ? Date.parse(proposal.expires_at) <= Date.now() : false;
  const isPending = proposal?.status === 'pending' && !isExpired;
  const latestVerification = verifications.length > 0 ? verifications[verifications.length - 1] : null;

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
    } finally {
      setBusy(false);
    }
  };

  if (!proposal && !operation && !latestVerification) {
    return null;
  }

  return (
    <section
      aria-label="Action Proposal and Canonical Readback"
      className="rounded-xl border border-[#6366F1]/50 bg-[#18212E] p-4 space-y-4 shadow-md"
    >
      {/* Proposal Section */}
      {proposal && (
        <div className="space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#2A3649] pb-3">
            <div className="flex items-center gap-2 flex-wrap">
              <ShieldCheck className="w-5 h-5 text-[#818CF8]" aria-hidden="true" />
              <h3 className="text-sm font-semibold text-slate-100">
                Action Proposal &amp; Canonical Readback
              </h3>
              <span className="font-mono text-xs px-2 py-0.5 rounded bg-[#10151E] text-[#818CF8] border border-[#6366F1]/40">
                {proposal.challenge_id}
              </span>
            </div>

            <div className="flex items-center gap-2 flex-wrap">
              <span
                className={`inline-flex items-center gap-1 text-xs font-mono font-semibold px-2.5 py-0.5 rounded border ${
                  proposal.status === 'approved'
                    ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
                    : proposal.status === 'pending' && !isExpired
                      ? 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/50'
                      : 'bg-rose-950/90 text-rose-200 border-[#EF4444]/50'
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
              <span className="text-xs font-mono text-slate-300">
                inc rev {proposal.incident_revision} • act rev {proposal.action_revision}
              </span>
            </div>
          </div>

          {/* Immutable Canonical Fields */}
          <dl className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-2.5 text-xs bg-[#10151E] p-3 rounded-lg border border-[#2A3649]">
            <div>
              <dt className="text-slate-400">Action Kind</dt>
              <dd className="font-mono text-slate-100 font-semibold">{proposal.action_kind}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Severity &amp; Assignee</dt>
              <dd className="font-mono text-slate-100">
                {String(payload.severity || incident.severity)} • {String(payload.assignee || 'unassigned')}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400">Target Repo / Jira</dt>
              <dd className="font-mono text-slate-100 truncate">
                {String(payload.target_repo || 'n/a')} / {String(payload.target_jira_project || 'n/a')}
              </dd>
            </div>
            <div className="sm:col-span-2">
              <dt className="text-slate-400">Canonical Title</dt>
              <dd className="text-slate-100 font-medium">{String(payload.title || incident.title)}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Digest &amp; Expiry</dt>
              <dd className="font-mono text-slate-200 truncate" title={proposal.canonical_hash}>
                {proposal.canonical_hash.slice(0, 12)}… • {new Date(proposal.expires_at).toLocaleTimeString()}
              </dd>
            </div>
          </dl>

          {/* Deterministic Canonical Readback Box */}
          <div className="rounded-lg bg-[#10151E] border border-[#6366F1]/40 p-3 space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-semibold text-[#818CF8]">
                Deterministic Canonical Readback (Non-LLM)
              </span>
              <button
                type="button"
                onClick={toggleReadbackSpeech}
                className="min-h-[36px] inline-flex items-center gap-1.5 px-2.5 py-1 rounded bg-[#18212E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs"
              >
                {speakingReadback ? (
                  <>
                    <VolumeX className="w-3.5 h-3.5 text-[#EF4444]" aria-hidden="true" />
                    Stop Readback
                  </>
                ) : (
                  <>
                    <Volume2 className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
                    Speak Readback
                  </>
                )}
              </button>
            </div>
            <p className="text-xs font-mono text-slate-200 leading-relaxed">{proposal.readback_text}</p>
          </div>

          {/* Voice Confirmation Gate Feedback (non-mutating; on-screen click always required) */}
          {voiceFeedback && (
            <div
              role="status"
              aria-live="polite"
              className={`p-3 rounded-lg border text-xs flex items-start gap-2 ${
                voiceFeedback.accepted
                  ? 'bg-emerald-950/70 border-[#22C55E]/50 text-emerald-200'
                  : 'bg-amber-950/70 border-[#F59E0B]/50 text-amber-200'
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
                    ? 'Voice Confirmation Noted (Click Approve Below to Execute)'
                    : voiceFeedback.intent === 'reject'
                      ? 'Voice Rejection Noted (Click Reject Below to Confirm)'
                      : 'Voice Input Needs Clarification'}
                  {voiceFeedback.transcript ? `: "${voiceFeedback.transcript}"` : ''}
                </div>
                <div className="text-slate-200 mt-0.5">{voiceFeedback.reason}</div>
              </div>
            </div>
          )}

          {isGuest && isPending && (
            <div className="p-3 rounded-lg bg-amber-950/60 border border-[#F59E0B]/50 text-xs text-amber-200 flex flex-wrap items-center justify-between gap-2">
              <span>Guest read-only sessions cannot approve, edit, or execute external actions.</span>
              <button
                type="button"
                onClick={onOpenSessionModal}
                className="min-h-[36px] px-3 py-1 rounded bg-[#4F46E5] hover:bg-[#4338CA] text-white font-semibold"
              >
                Switch to Reviewer Session
              </button>
            </div>
          )}

          {/* Edit Proposal Drawer */}
          {editMode && isPending && (
            <div className="space-y-2.5 p-3 rounded-lg bg-[#10151E] border border-[#F59E0B]/50">
              <div className="text-xs text-amber-200 flex items-center gap-1.5 font-medium">
                <AlertTriangle className="w-4 h-4 text-[#F59E0B]" aria-hidden="true" />
                Editing invalidates proposal {proposal.proposal_id} and generates a new canonical challenge.
              </div>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                <div>
                  <label htmlFor="edit-prop-title" className="block text-xs text-slate-300 mb-1">
                    Title
                  </label>
                  <input
                    id="edit-prop-title"
                    value={editTitle}
                    onChange={(e) => setEditTitle(e.target.value)}
                    className="w-full min-h-[40px] px-2.5 py-1.5 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                  />
                </div>
                <div>
                  <label htmlFor="edit-prop-assignee" className="block text-xs text-slate-300 mb-1">
                    Assignee
                  </label>
                  <input
                    id="edit-prop-assignee"
                    value={editAssignee}
                    onChange={(e) => setEditAssignee(e.target.value)}
                    className="w-full min-h-[40px] px-2.5 py-1.5 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                  />
                </div>
              </div>
              <div>
                <label htmlFor="edit-prop-sev" className="block text-xs text-slate-300 mb-1">
                  Severity
                </label>
                <select
                  id="edit-prop-sev"
                  value={editSeverity}
                  onChange={(e) => setEditSeverity(e.target.value as 'P1' | 'P2' | 'P3' | 'P4')}
                  className="min-h-[40px] px-2.5 py-1.5 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                >
                  <option value="P1">P1</option>
                  <option value="P2">P2</option>
                  <option value="P3">P3</option>
                  <option value="P4">P4</option>
                </select>
              </div>
              <div>
                <label htmlFor="edit-prop-desc" className="block text-xs text-slate-300 mb-1">
                  Description
                </label>
                <textarea
                  id="edit-prop-desc"
                  rows={2}
                  value={editDescription}
                  onChange={(e) => setEditDescription(e.target.value)}
                  className="w-full p-2 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                />
              </div>
              <div className="flex flex-wrap gap-2 justify-end">
                <button
                  type="button"
                  onClick={() => setEditMode(false)}
                  className="min-h-[44px] px-3 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-200 text-xs"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => handleDecision('edit')}
                  className="min-h-[44px] px-4 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-semibold text-xs disabled:opacity-50"
                >
                  Save Edit &amp; Invalidate Prior Proposal
                </button>
              </div>
            </div>
          )}

          {showRejectInput && isPending && (
            <div className="space-y-2 p-3 rounded-lg bg-[#10151E] border border-[#EF4444]/50">
              <label htmlFor="reject-reason-input" className="block text-xs text-slate-200">
                Rejection Reason
              </label>
              <input
                id="reject-reason-input"
                value={rejectReason}
                onChange={(e) => setRejectReason(e.target.value)}
                placeholder="Reason for rejecting this action proposal…"
                className="w-full min-h-[40px] px-2.5 py-1.5 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
              />
              <div className="flex justify-end gap-2">
                <button
                  type="button"
                  onClick={() => setShowRejectInput(false)}
                  className="min-h-[44px] px-3 py-1.5 rounded bg-slate-800 text-slate-200 text-xs"
                >
                  Cancel
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => handleDecision('reject')}
                  className="min-h-[44px] px-4 py-1.5 rounded bg-[#DC2626] hover:bg-red-700 text-white font-semibold text-xs disabled:opacity-50"
                >
                  Confirm Rejection
                </button>
              </div>
            </div>
          )}

          {/* Action Buttons */}
          {isPending && !editMode && !showRejectInput && (
            <div className="space-y-2.5">
              <div>
                <label htmlFor="confirm-phrase-input" className="block text-xs text-slate-300 mb-1">
                  Optional Typed Confirmation Phrase (defaults to exact challenge match on button click)
                </label>
                <input
                  id="confirm-phrase-input"
                  value={confirmationPhrase}
                  onChange={(e) => setConfirmationPhrase(e.target.value)}
                  placeholder={`Confirm challenge ${proposal.challenge_id}`}
                  className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs font-mono text-slate-100"
                />
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => handleDecision('approve')}
                  className="flex-1 min-h-[44px] inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-[#16A34A] hover:bg-emerald-700 text-white font-semibold text-xs transition-colors disabled:opacity-40"
                >
                  <CheckCheck className="w-4 h-4" aria-hidden="true" />
                  <span>{busy ? 'Executing…' : 'Approve & Execute Action'}</span>
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => setEditMode(true)}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-100 border border-[#2A3649] text-xs font-medium disabled:opacity-40"
                >
                  <Edit3 className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
                  <span>Edit</span>
                </button>
                <button
                  type="button"
                  disabled={busy || isGuest}
                  onClick={() => setShowRejectInput(true)}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-rose-950/80 hover:bg-rose-900 text-rose-200 border border-[#EF4444]/50 text-xs font-medium disabled:opacity-40"
                >
                  <XOctagon className="w-4 h-4" aria-hidden="true" />
                  <span>Reject</span>
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      {/* Operation & Reconciliation Status */}
      {operation && (
        <div className="pt-3 border-t border-[#2A3649] space-y-2.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <ShieldAlert className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              <span className="text-xs font-semibold text-slate-100">
                Operation Ledger ({operation.operation_id})
              </span>
            </div>
            <span
              className={`text-xs font-mono font-semibold px-2 py-0.5 rounded border ${
                operation.status === 'COMPLETED'
                  ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
                  : operation.status === 'UNKNOWN' || operation.status === 'PARTIAL'
                    ? 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/50'
                    : 'bg-indigo-950/90 text-indigo-200 border-[#6366F1]/50'
              }`}
            >
              {operation.status} • {operation.attempts} attempt(s)
            </span>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 text-xs">
            {Object.entries(operation.effects || {}).map(([effKey, effStatus]) => (
              <div key={effKey} className="p-2 rounded bg-[#10151E] border border-[#2A3649]">
                <div className="text-[11px] text-slate-400 truncate">{effKey}</div>
                <div className="font-mono font-semibold text-slate-100 mt-0.5">{effStatus}</div>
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
                    className="flex flex-wrap items-center justify-between gap-2 text-xs bg-[#10151E] p-2.5 rounded border border-[#2A3649]"
                  >
                    <div className="flex items-center gap-2 font-mono">
                      <CheckCircle2
                        className={`w-3.5 h-3.5 ${rec.verified_via_get ? 'text-[#22C55E]' : 'text-[#F59E0B]'}`}
                        aria-hidden="true"
                      />
                      <span className="text-slate-100">{rec.provider}</span>
                      <span className="text-slate-300">{rec.external_id}</span>
                      <span className="text-[11px] text-slate-400">
                        ({rec.verified_via_get ? 'GET verified' : rec.status})
                      </span>
                    </div>
                    {url && (
                      <a
                        href={url}
                        target="_blank"
                        rel="noreferrer noopener"
                        className="inline-flex items-center gap-1 text-[#818CF8] hover:text-indigo-200 underline underline-offset-2"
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
            <div className="p-3 rounded-lg bg-amber-950/60 border border-[#F59E0B]/50 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-200">
              <span>
                External outcome uncertain. Reconcile via provider GET/readback before any retry.
              </span>
              <button
                type="button"
                disabled={busy}
                onClick={handleReconcile}
                className="min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded bg-amber-600 hover:bg-amber-500 text-white font-semibold"
              >
                <RefreshCw className={`w-3.5 h-3.5 ${busy ? 'animate-spin' : ''}`} aria-hidden="true" />
                Reconcile Status
              </button>
            </div>
          )}

          {incident.status !== 'RESOLVED' && (operation.status === 'COMPLETED' || operation.status === 'PARTIAL') && (
            <div className="pt-2 flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs text-slate-300">
                Run same-input regression on reviewed <code className="text-[#818CF8]">fixed</code> sandbox artifact before closure:
              </span>
              <button
                type="button"
                disabled={busy || isGuest}
                onClick={handleVerifyAndClose}
                className="min-h-[44px] inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white font-semibold text-xs disabled:opacity-40"
              >
                <FlaskConical className="w-4 h-4" aria-hidden="true" />
                Verify Fixed Artifact &amp; Close Incident
              </button>
            </div>
          )}
        </div>
      )}

      {/* Regression Before / After Verification Result */}
      {latestVerification && (
        <div className="pt-3 border-t border-[#2A3649] space-y-2">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <FlaskConical className="w-4 h-4 text-[#22C55E]" aria-hidden="true" />
              <span className="text-xs font-semibold text-slate-100">
                Before / After Sandbox Regression Verification
              </span>
            </div>
            <span
              className={`text-xs font-mono font-semibold px-2 py-0.5 rounded border ${
                latestVerification.passed
                  ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
                  : 'bg-rose-950/90 text-rose-200 border-[#EF4444]/50'
              }`}
            >
              {latestVerification.passed ? 'PASSED & VERIFIED' : 'FAILED'} • {latestVerification.runtime_sha.slice(0, 10)}
            </span>
          </div>
          <div className="text-xs font-mono text-slate-300">
            pytest: {latestVerification.pytest_summary} • same_input_verified:{' '}
            {String(latestVerification.same_input_verified)} • trace: {latestVerification.trace_id}
          </div>
          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
            <div className="p-2.5 rounded-lg bg-[#10151E] border border-[#EF4444]/40">
              <div className="font-mono text-rose-300 font-semibold mb-1">Before (bad)</div>
              <pre className="text-[11px] font-mono text-slate-200 whitespace-pre-wrap break-all">
                {JSON.stringify(latestVerification.before_outcome, null, 2)}
              </pre>
            </div>
            <div className="p-2.5 rounded-lg bg-[#10151E] border border-[#22C55E]/40">
              <div className="font-mono text-emerald-300 font-semibold mb-1">After (fixed)</div>
              <pre className="text-[11px] font-mono text-slate-200 whitespace-pre-wrap break-all">
                {JSON.stringify(latestVerification.after_outcome, null, 2)}
              </pre>
            </div>
          </div>
        </div>
      )}

      {error && (
        <div role="alert" className="p-3 rounded-lg bg-rose-950/70 border border-[#EF4444]/60 text-xs text-rose-200">
          {error}
        </div>
      )}
    </section>
  );
};
