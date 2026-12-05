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
  onIncidentsChanged?: () => Promise<void> | void;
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
  onIncidentsChanged,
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
      // Non-blocking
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

  const isGuest = session?.role !== 'reviewer' && session?.role !== 'visitor';

  const handleExecute = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isGuest) {
      setError('Guest read-only sessions cannot execute sandbox transfers. Start a Visitor or Reviewer session.');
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
      await onIncidentsChanged?.();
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
      await onIncidentsChanged?.();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to reset scoped sandbox data');
      setResetModalOpen(false);
    } finally {
      setResetting(false);
    }
  };

  const activePreset: 'A' | 'B' | null =
    amountMinor === 4500000 &&
    transferType === 'same_day' &&
    tier === 'standard' &&
    clockCase === 'early_morning_ist'
      ? 'A'
      : amountMinor === 10000000 &&
          transferType === 'same_day' &&
          tier === 'standard' &&
          clockCase === 'midday_ist'
        ? 'B'
        : null;

  return (
    <div className="max-w-5xl mx-auto w-full p-4 sm:p-6 space-y-5">
      {/* Synthetic-Only Banner */}
      <div
        role="note"
        className="rounded-2xl border border-[var(--cc-warning-border)] bg-[var(--cc-warning-soft)] px-4 py-3 flex flex-wrap items-center justify-between gap-2 text-xs text-[var(--cc-text)]"
      >
        <div className="flex items-center gap-2">
          <AlertTriangle className="w-4 h-4 text-[var(--cc-warning-fg)] shrink-0" aria-hidden="true" />
          <span>
            <strong className="text-[var(--cc-warning-fg)]">SYNTHETIC DATA ONLY:</strong> Isolated{' '}
            <code className="font-mono text-[var(--cc-text)]">transfers-demo-app</code> sandbox. No real financial operations or customer PII.
          </span>
        </div>
        {revisionInfo && (
          <span className="inline-flex items-center gap-1.5 font-mono px-2.5 py-0.5 rounded-md bg-[var(--cc-surface)] text-[var(--cc-text)] border border-[var(--cc-border)]">
            <GitCommit className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            Synthetic Module:{' '}
            <strong className={revisionInfo.artifact_id === 'fixed' ? 'text-[var(--cc-success-fg)]' : 'text-[var(--cc-warning-fg)]'}>
              {revisionInfo.artifact_id}
            </strong>{' '}
            ({revisionInfo.runtime_sha.slice(0, 10)})
          </span>
        )}
      </div>

      {/* Header */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-semibold tracking-tight text-[var(--cc-text)]">
            Transfers Sandbox
          </h1>
          <p className="text-xs sm:text-sm text-[var(--cc-text-muted)] mt-0.5">
            Vary transfer parameters and injected UTC/IST clock boundaries to trigger authentic failures and test fixes.
          </p>
        </div>
        <button
          type="button"
          disabled={isGuest}
          onClick={() => setResetModalOpen(true)}
          className="min-h-[42px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-alt)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium disabled:opacity-40"
        >
          <RotateCcw className="w-4 h-4 text-[var(--cc-warning-fg)]" aria-hidden="true" />
          <span>Reset Session Data</span>
        </button>
      </div>

      {isGuest && (
        <div className="p-3 rounded-xl bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] text-xs text-[var(--cc-warning-fg)] flex flex-wrap items-center justify-between gap-2">
          <span>Guest read-only mode cannot submit new sandbox transactions.</span>
          <button
            type="button"
            onClick={onOpenSessionModal}
            className="min-h-[36px] px-3 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold"
          >
            Start Active Session
          </button>
        </div>
      )}

      {/* Curated Scenario Presets */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-3">
        <button
          type="button"
          onClick={() => {
            setAmountMinor(4500000);
            setTransferType('same_day');
            setTier('standard');
            setClockCase('early_morning_ist');
          }}
          aria-pressed={activePreset === 'A'}
          className={`text-left p-4 rounded-2xl border transition-colors space-y-2 shadow-[var(--cc-shadow-sm)] ${
            activePreset === 'A'
              ? 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent)]'
              : 'bg-[var(--cc-surface)] border-[var(--cc-border)] hover:border-[var(--cc-accent-border)]'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[var(--cc-accent-fg)]">
              Scenario A {activePreset === 'A' ? '· Selected' : '· Preset'}
            </span>
            <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">₹45,000 @ 00:30 IST</span>
          </div>
          <div className="text-xs text-[var(--cc-text)] font-medium">
            Midnight Same-Day Settlement Rejection
          </div>
          <div className="text-xs text-[var(--cc-text-secondary)] leading-relaxed">
            <strong>Observable failure:</strong> Early-morning transfer stops with a window rejection instead of queuing or settling.
          </div>
          <div className="text-[11px] text-[var(--cc-text-muted)]">
            <strong>Investigate:</strong> Window checks, UTC vs IST clock conversion, and policy docs.
          </div>
        </button>

        <button
          type="button"
          onClick={() => {
            setAmountMinor(10000000);
            setTransferType('same_day');
            setTier('standard');
            setClockCase('midday_ist');
          }}
          aria-pressed={activePreset === 'B'}
          className={`text-left p-4 rounded-2xl border transition-colors space-y-2 shadow-[var(--cc-shadow-sm)] ${
            activePreset === 'B'
              ? 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent)]'
              : 'bg-[var(--cc-surface)] border-[var(--cc-border)] hover:border-[var(--cc-accent-border)]'
          }`}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-xs font-semibold text-[var(--cc-accent-fg)]">
              Scenario B {activePreset === 'B' ? '· Selected' : '· Preset'}
            </span>
            <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">₹1,00,000 @ 12:00 IST</span>
          </div>
          <div className="text-xs text-[var(--cc-text)] font-medium">
            High-Value Daytime Limit &amp; Fee Discrepancy
          </div>
          <div className="text-xs text-[var(--cc-text-secondary)] leading-relaxed">
            <strong>Observable failure:</strong> Boundary-amount transfer applies an anomalous fee or stalls under cap checks.
          </div>
          <div className="text-[11px] text-[var(--cc-text-muted)]">
            <strong>Investigate:</strong> Threshold boundaries, fee rounding behavior, and service handler code.
          </div>
        </button>
      </div>

      {/* Transaction Execution Form */}
      <form
        onSubmit={handleExecute}
        className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 sm:p-5 space-y-4 shadow-[var(--cc-shadow-sm)]"
      >
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-sm font-semibold text-[var(--cc-text)] flex items-center gap-2">
            <FlaskConical className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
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
              className={`min-h-[34px] px-2.5 py-1 rounded-lg border text-[11px] font-mono transition-colors ${
                activePreset === 'A'
                  ? 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent)] text-[var(--cc-accent-fg)] font-semibold'
                  : 'bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] border-[var(--cc-border)] text-[var(--cc-text-secondary)]'
              }`}
            >
              Scenario A: ₹45,000 @ 00:30 IST
            </button>
            <button
              type="button"
              onClick={() => {
                setAmountMinor(10000000);
                setTransferType('same_day');
                setTier('standard');
                setClockCase('midday_ist');
              }}
              className={`min-h-[34px] px-2.5 py-1 rounded-lg border text-[11px] font-mono transition-colors ${
                activePreset === 'B'
                  ? 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent)] text-[var(--cc-accent-fg)] font-semibold'
                  : 'bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] border-[var(--cc-border)] text-[var(--cc-text-secondary)]'
              }`}
            >
              Scenario B: ₹1,00,000 @ 12:00 IST
            </button>
          </div>
        </div>

        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 gap-4">
          <div>
            <label htmlFor="sb-amount-minor" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
              Amount (minor units / paise) — {formatInrFromMinor(amountMinor || 0)}
            </label>
            <input
              id="sb-amount-minor"
              aria-label="Amount in minor units (paise)"
              type="number"
              min={1}
              max={1000000000}
              value={amountMinor}
              onChange={(e) => setAmountMinor(Number(e.target.value))}
              className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-sm font-mono text-[var(--cc-text)]"
              required
            />
          </div>

          <div>
            <label htmlFor="sb-transfer-type" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
              Transfer Type
            </label>
            <select
              id="sb-transfer-type"
              value={transferType}
              onChange={(e) => setTransferType(e.target.value as SandboxTransferRequest['transfer_type'])}
              className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-sm text-[var(--cc-text)]"
            >
              <option value="same_day">same_day</option>
              <option value="standard">standard</option>
              <option value="neft">neft</option>
              <option value="rtgs">rtgs</option>
            </select>
          </div>

          <div>
            <label htmlFor="sb-tier" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
              Service Tier
            </label>
            <select
              id="sb-tier"
              value={tier}
              onChange={(e) => setTier(e.target.value as SandboxTransferRequest['tier'])}
              className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-sm text-[var(--cc-text)]"
            >
              <option value="standard">standard (1.25%)</option>
              <option value="express">express (2.00%)</option>
            </select>
          </div>

          <div className="sm:col-span-2">
            <label htmlFor="sb-clock-case" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
              Deterministic Injected Clock Boundary
            </label>
            <select
              id="sb-clock-case"
              value={clockCase}
              onChange={(e) => setClockCase(e.target.value as SandboxTransferRequest['clock_case'])}
              className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-sm text-[var(--cc-text)]"
            >
              <option value="early_morning_ist">
                early_morning_ist — 00:30 IST / 19:00 UTC (Midnight window)
              </option>
              <option value="midday_ist">
                midday_ist — 12:00 IST / 06:30 UTC (Daytime window)
              </option>
              <option value="after_cutoff_ist">
                after_cutoff_ist — 16:05 IST / 10:35 UTC (Late afternoon window)
              </option>
              <option value="custom">custom — Explicit UTC ISO-8601 timestamp</option>
            </select>
          </div>

          <div>
            <label htmlFor="sb-idem-key" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
              Idempotency Key (optional)
            </label>
            <div className="flex gap-1.5">
              <input
                id="sb-idem-key"
                type="text"
                value={idempotencyKey}
                onChange={(e) => setIdempotencyKey(e.target.value)}
                placeholder="auto-generated if blank"
                className="flex-1 min-w-0 min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs font-mono text-[var(--cc-text)]"
              />
              <button
                type="button"
                onClick={() => setIdempotencyKey(`idem-${Date.now().toString(36)}`)}
                className="min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)] font-medium"
              >
                New
              </button>
            </div>
          </div>

          {clockCase === 'custom' && (
            <div className="sm:col-span-3">
              <label htmlFor="sb-clock-override" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
                Custom Clock Override (ISO-8601 UTC)
              </label>
              <input
                id="sb-clock-override"
                type="text"
                value={clockOverrideUtc}
                onChange={(e) => setClockOverrideUtc(e.target.value)}
                className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-sm font-mono text-[var(--cc-text)]"
              />
            </div>
          )}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
          <span className="text-xs text-[var(--cc-text-muted)]">
            Fixed artifact selection is governed by explicit on-screen approval and verification inside Workspace.
          </span>
          <div className="flex items-center gap-2">
            {executing && (
              <button
                type="button"
                onClick={() => abortRef.current?.abort()}
                className="min-h-[42px] px-3.5 py-2 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)] text-xs font-medium"
              >
                Cancel
              </button>
            )}
            <button
              type="submit"
              disabled={executing || isGuest}
              className="min-h-[44px] inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-sm font-semibold transition-colors disabled:opacity-40"
            >
              <Play className="w-4 h-4" aria-hidden="true" />
              <span>{executing ? 'Executing Transfer…' : 'Execute Sandbox Transfer'}</span>
            </button>
          </div>
        </div>
      </form>

      {error && (
        <div role="alert" className="p-3 rounded-xl bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)]">
          {error}
        </div>
      )}

      {resetNotice && (
        <div role="status" className="p-3 rounded-xl bg-[var(--cc-success-soft)] border border-[var(--cc-success-border)] text-xs text-[var(--cc-success-fg)]">
          {resetNotice}
        </div>
      )}

      {/* Live Transaction Result */}
      {result && (
        <section
          aria-label="Sandbox execution result"
          className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 sm:p-5 space-y-4 shadow-[var(--cc-shadow-sm)]"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--cc-border)] pb-3">
            <div className="flex items-center gap-2 flex-wrap">
              {result.ok ? (
                <span className="inline-flex items-center gap-1.5 text-xs font-mono font-semibold px-2.5 py-1 rounded-md bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border border-[var(--cc-success-border)]">
                  <CheckCircle2 className="w-4 h-4" aria-hidden="true" />
                  <span>SUCCEEDED (HTTP {result.http_status})</span>
                </span>
              ) : (
                <span className="inline-flex items-center gap-1.5 text-xs font-mono font-semibold px-2.5 py-1 rounded-md bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border border-[var(--cc-danger-border)]">
                  <XCircle className="w-4 h-4" aria-hidden="true" />
                  <span>FAILED (HTTP {result.http_status})</span>
                </span>
              )}
              <span className="font-mono text-xs text-[var(--cc-text)]">
                {result.transfer_id} · {result.status}
              </span>
              {result.deduplicated && (
                <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border border-[var(--cc-accent-border)]">
                  Deduplicated Incident
                </span>
              )}
            </div>

            {result.incident_id && (
              <button
                type="button"
                onClick={() => onInvestigateIncident(result.incident_id!)}
                className="min-h-[44px] inline-flex items-center gap-2 px-4 py-2 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold"
              >
                <span>Investigate Incident ({result.incident_id})</span>
                <ArrowRight className="w-4 h-4" aria-hidden="true" />
              </button>
            )}
          </div>

          <dl className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 text-xs bg-[var(--cc-surface-alt)] p-3.5 rounded-xl border border-[var(--cc-border)]">
            <div>
              <dt className="text-[var(--cc-text-muted)]">Trace ID</dt>
              <dd className="font-mono text-[var(--cc-accent-fg)] font-semibold mt-0.5 break-all">{result.trace_id}</dd>
            </div>
            <div>
              <dt className="text-[var(--cc-text-muted)]">Artifact &amp; SHA</dt>
              <dd className="font-mono text-[var(--cc-text)] mt-0.5">
                {result.artifact_id} · {result.runtime_sha.slice(0, 12)}
              </dd>
            </div>
            <div>
              <dt className="text-[var(--cc-text-muted)]">Amount &amp; Fee</dt>
              <dd className="font-mono text-[var(--cc-text)] mt-0.5">
                {formatInrFromMinor(result.amount_minor)} (fee {formatInrFromMinor(result.fee_minor)})
              </dd>
            </div>
            <div>
              <dt className="text-[var(--cc-text-muted)] flex items-center gap-1">
                <Clock className="w-3.5 h-3.5" aria-hidden="true" /> Evaluated Clock
              </dt>
              <dd className="font-mono text-[var(--cc-text-secondary)] mt-0.5">
                {result.evaluated_clock_ist} / {result.evaluated_clock_utc}
              </dd>
            </div>
          </dl>

          {!result.ok && (
            <div className="p-3.5 rounded-xl bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs space-y-1.5">
              <div className="font-mono font-semibold text-[var(--cc-danger-fg)]">
                {result.error_code || 'EXECUTION_ERROR'}: {result.error_message}
              </div>
              {(result.culprit_file || result.log_ids.length > 0) && (
                <div className="font-mono text-[var(--cc-text-secondary)] flex flex-wrap gap-4">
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
          className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--cc-backdrop)] backdrop-blur-sm p-4"
          onClick={() => setResetModalOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-labelledby="reset-modal-title"
        >
          <div
            className="w-full max-w-md rounded-2xl bg-[var(--cc-surface)] border border-[var(--cc-border)] p-5 space-y-4 shadow-[var(--cc-shadow-lg)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-[var(--cc-warning-fg)]">
                <ShieldAlert className="w-5 h-5" aria-hidden="true" />
                <h2 id="reset-modal-title" className="text-base font-semibold text-[var(--cc-text)]">
                  Confirm Scoped Sandbox Reset
                </h2>
              </div>
              <button
                type="button"
                onClick={() => setResetModalOpen(false)}
                aria-label="Cancel reset"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:bg-[var(--cc-surface-alt)]"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <p className="text-xs sm:text-sm text-[var(--cc-text-secondary)] leading-relaxed">
              This resets only disposable synthetic sandbox transactions and artifacts for your current scoped session
              ({session?.tenant_id || 'current tenant'}). Sibling sessions and configuration are never affected.
            </p>
            <div className="flex justify-end gap-2.5">
              <button
                type="button"
                onClick={() => setResetModalOpen(false)}
                className="min-h-[42px] px-4 py-2 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium"
              >
                Cancel
              </button>
              <button
                ref={confirmResetBtnRef}
                type="button"
                disabled={resetting}
                onClick={handleConfirmReset}
                className="min-h-[42px] px-4 py-2 rounded-lg bg-[#DC2626] hover:bg-red-700 text-white text-xs font-semibold disabled:opacity-50"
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
