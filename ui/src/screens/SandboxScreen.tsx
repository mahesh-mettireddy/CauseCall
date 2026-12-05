import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  DemoSessionInfo,
  SandboxTransactionResult,
  SandboxTransferRequest,
} from '../contracts';
import {
  executeSandboxTransaction,
  getSandboxRevision,
  resetSandboxDisposable,
} from '../api';
import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  FlaskConical,
  GitCommit,
  Play,
  RotateCcw,
  ShieldAlert,
  X,
  XCircle,
} from 'lucide-react';

interface SandboxScreenProps {
  session: DemoSessionInfo | null;
  onInvestigateIncident: (incidentId: string) => void;
  onOpenSessionModal: () => void;
}

function formatInrFromMinor(minor: number): string {
  const inr = minor / 100;
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: 'INR',
    minimumFractionDigits: 2,
  }).format(inr);
}

export const SandboxScreen: React.FC<SandboxScreenProps> = ({
  session,
  onInvestigateIncident,
  onOpenSessionModal,
}) => {
  const [amountMinor, setAmountMinor] = useState<number>(4500000);
  const [transferType, setTransferType] = useState<SandboxTransferRequest['transfer_type']>('same_day');
  const [tier, setTier] = useState<SandboxTransferRequest['tier']>('standard');
  const [clockCase, setClockCase] = useState<SandboxTransferRequest['clock_case']>('early_morning_ist');
  const [clockOverrideUtc, setClockOverrideUtc] = useState<string>('2026-12-05T19:00:00Z');
  const [idempotencyKey, setIdempotencyKey] = useState<string>('');
  const [executing, setExecuting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<SandboxTransactionResult | null>(null);
  const [revisionInfo, setRevisionInfo] = useState<{
    artifact_id: 'bad' | 'fixed';
    runtime_sha: string;
    summary?: string;
  } | null>(null);
  const [resetModalOpen, setResetModalOpen] = useState(false);
  const [resetting, setResetting] = useState(false);
  const [resetNotice, setResetNotice] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const confirmResetBtnRef = useRef<HTMLButtonElement>(null);

  const loadRevision = useCallback(async () => {
    try {
      const rev = await getSandboxRevision();
      setRevisionInfo(rev);
    } catch {
      // Non-blocking if sandbox endpoint not mounted yet
    }
  }, []);

  useEffect(() => {
    if (session?.session_id) {
      loadRevision();
    }
  }, [loadRevision, session?.session_id]);

  useEffect(() => {
    if (!resetModalOpen) return;
    confirmResetBtnRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setResetModalOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [resetModalOpen]);

  const isGuest = session?.role !== 'reviewer';

  const handleExecute = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isGuest) {
      setError('Guest read-only sessions cannot execute sandbox transfers. Start a Reviewer session.');
      return;
    }
    setExecuting(true);
    setError(null);
    setResetNotice(null);
    abortRef.current = new AbortController();
    try {
      const req: SandboxTransferRequest = {
        amount_minor: Math.max(1, Math.round(amountMinor)),
        transfer_type: transferType,
        tier,
        clock_case: clockCase,
        clock_override_utc: clockCase === 'custom' ? clockOverrideUtc.trim() || undefined : undefined,
        idempotency_key: idempotencyKey.trim() || undefined,
      };
      const tx = await executeSandboxTransaction(req, abortRef.current.signal);
      setResult(tx);
      await loadRevision();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Sandbox request failed');
    } finally {
      setExecuting(false);
    }
  };

  const handleConfirmReset = async () => {
    setResetting(true);
    setError(null);
    try {
      const res = await resetSandboxDisposable();
      setResult(null);
      setResetNotice(res.message || 'Scoped session sandbox data reset.');
      setResetModalOpen(false);
      await loadRevision();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to reset scoped sandbox data');
      setResetModalOpen(false);
    } finally {
      setResetting(false);
    }
  };

  return (
    <div className="max-w-5xl mx-auto w-full p-4 sm:p-6 space-y-5">
      {/* Synthetic-Only Banner */}
      <div
        role="note"
        className="rounded-xl border border-[#F59E0B]/50 bg-amber-950/50 px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-100"
      >
        <div className="flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-[#F59E0B] shrink-0" aria-hidden="true" />
          <span>
            <strong>SYNTHETIC DATA ONLY:</strong> Isolated{' '}
            <code className="font-mono text-amber-200">transfers-demo-app</code> sandbox. No real financial operations or customer PII.
          </span>
        </div>
        {revisionInfo && (
          <span className="inline-flex items-center gap-1.5 font-mono px-2.5 py-0.5 rounded bg-[#10151E] text-slate-200 border border-[#2A3649]">
            <GitCommit className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
            Active Artifact: <strong className={revisionInfo.artifact_id === 'fixed' ? 'text-[#22C55E]' : 'text-[#F59E0B]'}>{revisionInfo.artifact_id}</strong> ({revisionInfo.runtime_sha.slice(0, 10)})
          </span>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-semibold text-slate-100">Transfers Sandbox</h1>
          <p className="text-xs sm:text-sm text-slate-300 mt-0.5">
            Vary transfer parameters and injected UTC/IST clock boundaries to observe real failures, traces, and before/after regression outcomes.
          </p>
        </div>
        <button
          type="button"
          disabled={isGuest}
          onClick={() => setResetModalOpen(true)}
          className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#18212E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium disabled:opacity-40"
        >
          <RotateCcw className="w-4 h-4 text-[#F59E0B]" aria-hidden="true" />
          <span>Reset Session Data</span>
        </button>
      </div>

      {isGuest && (
        <div className="p-3 rounded-xl bg-amber-950/60 border border-[#F59E0B]/50 text-xs text-amber-200 flex flex-wrap items-center justify-between gap-2">
          <span>Guest read-only mode cannot submit new sandbox transactions.</span>
          <button
            type="button"
            onClick={onOpenSessionModal}
            className="min-h-[36px] px-3 py-1 rounded bg-[#4F46E5] hover:bg-[#4338CA] text-white font-semibold"
          >
            Start Reviewer Session
          </button>
        </div>
      )}

      {/* Transaction Execution Form */}
      <form
        onSubmit={handleExecute}
        className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 sm:p-5 space-y-4"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-slate-100 flex items-center gap-2">
            <FlaskConical className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
            <span>Synthetic Transfer Parameters</span>
          </h2>
          <div className="flex flex-wrap gap-1.5">
            <button
              type="button"
              onClick={() => {
                setAmountMinor(4500000);
                setTransferType('same_day');
                setTier('standard');
                setClockCase('early_morning_ist');
              }}
              className="min-h-[36px] px-2.5 py-1 rounded bg-[#10151E] hover:bg-slate-800 border border-[#2A3649] text-[11px] font-mono text-[#818CF8]"
            >
              Preset: ₹45,000 @ 00:30 IST (Cutoff Bug)
            </button>
            <button
              type="button"
              onClick={() => {
                setAmountMinor(10000000);
                setTransferType('same_day');
                setTier('standard');
                setClockCase('midday_ist');
              }}
              className="min-h-[36px] px-2.5 py-1 rounded bg-[#10151E] hover:bg-slate-800 border border-[#2A3649] text-[11px] font-mono text-slate-200"
            >
              Preset: ₹1,00,000 @ 12:00 IST (Limit Boundary)
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          <div>
            <label htmlFor="sb-amount-minor" className="block text-xs font-medium text-slate-200 mb-1">
              Amount (minor units / paise) — {formatInrFromMinor(amountMinor || 0)}
            </label>
            <input
              id="sb-amount-minor"
              type="number"
              min={1}
              max={1000000000}
              value={amountMinor}
              onChange={(e) => setAmountMinor(Number(e.target.value))}
              className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-sm font-mono text-slate-100"
              required
            />
          </div>

          <div>
            <label htmlFor="sb-transfer-type" className="block text-xs font-medium text-slate-200 mb-1">
              Transfer Type
            </label>
            <select
              id="sb-transfer-type"
              value={transferType}
              onChange={(e) => setTransferType(e.target.value as SandboxTransferRequest['transfer_type'])}
              className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-sm text-slate-100"
            >
              <option value="same_day">same_day</option>
              <option value="standard">standard</option>
              <option value="neft">neft</option>
              <option value="rtgs">rtgs</option>
            </select>
          </div>

          <div>
            <label htmlFor="sb-tier" className="block text-xs font-medium text-slate-200 mb-1">
              Service Tier
            </label>
            <select
              id="sb-tier"
              value={tier}
              onChange={(e) => setTier(e.target.value as SandboxTransferRequest['tier'])}
              className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-sm text-slate-100"
            >
              <option value="standard">standard (1.25%)</option>
              <option value="express">express (2.00%)</option>
            </select>
          </div>

          <div className="sm:col-span-2">
            <label htmlFor="sb-clock-case" className="block text-xs font-medium text-slate-200 mb-1">
              Deterministic Injected Clock Boundary
            </label>
            <select
              id="sb-clock-case"
              value={clockCase}
              onChange={(e) => setClockCase(e.target.value as SandboxTransferRequest['clock_case'])}
              className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-sm text-slate-100"
            >
              <option value="early_morning_ist">
                early_morning_ist — 00:30 IST / 19:00 UTC (Next-day cutoff defect boundary)
              </option>
              <option value="midday_ist">
                midday_ist — 12:00 IST / 06:30 UTC (Normal daytime window)
              </option>
              <option value="after_cutoff_ist">
                after_cutoff_ist — 16:05 IST / 10:35 UTC (Post-cutoff window)
              </option>
              <option value="custom">custom — Explicit UTC ISO-8601 timestamp</option>
            </select>
          </div>

          <div>
            <label htmlFor="sb-idem-key" className="block text-xs font-medium text-slate-200 mb-1">
              Idempotency Key (optional)
            </label>
            <div className="flex gap-1.5">
              <input
                id="sb-idem-key"
                type="text"
                value={idempotencyKey}
                onChange={(e) => setIdempotencyKey(e.target.value)}
                placeholder="auto-generated if blank"
                className="flex-1 min-w-0 min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs font-mono text-slate-100"
              />
              <button
                type="button"
                onClick={() => setIdempotencyKey(`idem-${Date.now().toString(36)}`)}
                className="min-h-[44px] px-2.5 py-2 rounded-lg bg-[#10151E] hover:bg-slate-800 border border-[#2A3649] text-xs text-slate-200"
              >
                New
              </button>
            </div>
          </div>

          {clockCase === 'custom' && (
            <div className="sm:col-span-3">
              <label htmlFor="sb-clock-override" className="block text-xs font-medium text-slate-200 mb-1">
                Custom Clock Override (ISO-8601 UTC)
              </label>
              <input
                id="sb-clock-override"
                type="text"
                value={clockOverrideUtc}
                onChange={(e) => setClockOverrideUtc(e.target.value)}
                className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-sm font-mono text-slate-100"
              />
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <span className="text-xs text-slate-300">
            Note: Fixed artifact selection is strictly governed by the Action Approval &amp; Verification flow in Workspace.
          </span>
          <div className="flex items-center gap-2">
            {executing && (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="min-h-[44px] px-3.5 py-2 rounded-xl bg-slate-800 text-slate-200 text-xs font-medium"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={executing || isGuest}
              className="min-h-[44px] inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-sm font-semibold transition-colors disabled:opacity-40"
            >
              <Play className="w-4 h-4" aria-hidden="true" />
              <span>{executing ? 'Executing Transfer…' : 'Execute Sandbox Transfer'}</span>
            </button>
          </div>
        </div>
      </form>

      {error && (
        <div role="alert" className="p-3 rounded-xl bg-rose-950/70 border border-[#EF4444]/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      {resetNotice && (
        <div role="status" className="p-3 rounded-xl bg-emerald-950/60 border border-[#22C55E]/50 text-xs text-emerald-200">
          {resetNotice}
        </div>
      )}

      {/* Live Transaction Result */}
      {result && (
        <section
          aria-label="Sandbox execution result"
          className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 sm:p-5 space-y-4"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[#2A3649] pb-3">
            <div className="flex items-center gap-2 flex-wrap">
              {result.ok ? (
                <span className="inline-flex items-center gap-1.5 text-xs font-mono font-semibold px-2.5 py-1 rounded bg-emerald-950/90 text-emerald-200 border border-[#22C55E]/50">
                  <CheckCircle2 className="w-4 h-4 text-[#22C55E]" aria-hidden="true" />
                  <span>SUCCEEDED (HTTP {result.http_status})</span>
                </span>
              ) : (
                <span className="inline-flex items-center gap-1.5 text-xs font-mono font-semibold px-2.5 py-1 rounded bg-rose-950/90 text-rose-200 border border-[#EF4444]/50">
                  <XCircle className="w-4 h-4 text-[#EF4444]" aria-hidden="true" />
                  <span>FAILED (HTTP {result.http_status})</span>
                </span>
              )}
              <span className="font-mono text-xs text-slate-200">
                {result.transfer_id} • {result.status}
              </span>
              {result.deduplicated && (
                <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-indigo-950 text-indigo-200 border border-[#6366F1]/50">
                  Deduplicated Incident
                </span>
              )}
            </div>

            {result.incident_id && (
              <button
                type="button"
                onClick={() => onInvestigateIncident(result.incident_id!)}
                className="min-h-[44px] inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold"
              >
                <span>Investigate Incident ({result.incident_id})</span>
                <ArrowRight className="w-4 h-4" aria-hidden="true" />
              </button>
            )}
          </div>

          <dl className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs bg-[#10151E] p-3.5 rounded-xl border border-[#2A3649]">
            <div>
              <dt className="text-slate-400">Trace ID</dt>
              <dd className="font-mono text-[#818CF8] font-semibold mt-0.5 break-all">{result.trace_id}</dd>
            </div>
            <div>
              <dt className="text-slate-400">Artifact &amp; SHA</dt>
              <dd className="font-mono text-slate-100 mt-0.5">
                {result.artifact_id} • {result.runtime_sha.slice(0, 12)}
              </dd>
            </div>
            <div>
              <dt className="text-slate-400">Amount &amp; Fee</dt>
              <dd className="font-mono text-slate-100 mt-0.5">
                {formatInrFromMinor(result.amount_minor)} (fee {formatInrFromMinor(result.fee_minor)})
              </dd>
            </div>
            <div>
              <dt className="text-slate-400 flex items-center gap-1">
                <Clock className="w-3.5 h-3.5" aria-hidden="true" /> Evaluated Clock
              </dt>
              <dd className="font-mono text-slate-200 mt-0.5">
                {result.evaluated_clock_ist} / {result.evaluated_clock_utc}
              </dd>
            </div>
          </dl>

          {!result.ok && (
            <div className="p-3.5 rounded-xl bg-rose-950/40 border border-[#EF4444]/50 text-xs space-y-1.5">
              <div className="font-mono font-semibold text-rose-200">
                {result.error_code || 'EXECUTION_ERROR'}: {result.error_message}
              </div>
              {(result.culprit_file || result.log_ids.length > 0) && (
                <div className="font-mono text-slate-200 flex flex-wrap gap-4">
                  {result.culprit_file && (
                    <span>
                      Location: {result.culprit_file}
                      {result.culprit_line ? `:${result.culprit_line}` : ''}
                    </span>
                  )}
                  {result.log_ids.length > 0 && <span>Logs: {result.log_ids.join(', ')}</span>}
                </div>
              )}
            </div>
          )}
        </section>
      )}

      {/* Scoped Disposable Reset Confirmation Modal */}
      {resetModalOpen && (
        <div
          className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
          onClick={() => setResetModalOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-labelledby="reset-modal-title"
        >
          <div
            className="w-full max-w-md rounded-xl bg-[#18212E] border border-[#2A3649] p-5 space-y-4 shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-[#F59E0B]">
                <ShieldAlert className="w-5 h-5" aria-hidden="true" />
                <h2 id="reset-modal-title" className="text-base font-semibold text-slate-100">
                  Confirm Scoped Sandbox Reset
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setResetModalOpen(false)}
                aria-label="Cancel reset"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-300 hover:bg-slate-800"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <p className="text-xs sm:text-sm text-slate-300 leading-relaxed">
              This resets only disposable synthetic sandbox transactions and artifacts for your current scoped session
              ({session?.tenant_id || 'current tenant'}). Global production or sibling tenant data is never affected.
            </p>
            <div className="flex justify-end gap-2.5">
              <button
                type="button"
                onClick={() => setResetModalOpen(false)}
                className="min-h-[44px] px-4 py-2 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
              >
                Cancel
              </button>
              <button
                ref={confirmResetBtnRef}
                type="button"
                disabled={resetting}
                onClick={handleConfirmReset}
                className="min-h-[44px] px-4 py-2 rounded-lg bg-[#DC2626] hover:bg-red-700 text-white text-xs font-semibold disabled:opacity-50"
              >
                {resetting ? 'Resetting…' : 'Confirm Scoped Reset'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};
