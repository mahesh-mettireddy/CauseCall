import React, { useState, useEffect, useRef, useCallback } from 'react';
import { AuditChainEntry } from '../types';
import { getAuditChain, getIncidentAuditBundle, verifyAudit } from '../api';
import {
  X,
  ShieldCheck,
  ShieldAlert,
  RefreshCw,
  Link,
  Clock,
  ChevronRight,
  ChevronDown,
} from 'lucide-react';

interface AuditDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  investigationId?: string;
  incidentId?: string;
}

export const AuditDrawer: React.FC<AuditDrawerProps> = ({
  isOpen,
  onClose,
  investigationId,
  incidentId,
}) => {
  const [entries, setEntries] = useState<AuditChainEntry[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [verifying, setVerifying] = useState(false);
  const [verifyStatus, setVerifyStatus] = useState<{
    valid: boolean;
    entries_checked: number;
    message: string;
  } | null>(null);
  const [expandedSeq, setExpandedSeq] = useState<number | null>(null);
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);
  const onCloseRef = useRef(onClose);
  const fetchReqIdRef = useRef(0);

  useEffect(() => {
    onCloseRef.current = onClose;
  }, [onClose]);

  const fetchEntries = useCallback(async () => {
    const reqId = ++fetchReqIdRef.current;
    setLoading(true);
    setError(null);
    try {
      if (incidentId) {
        const bundle = await getIncidentAuditBundle(incidentId);
        if (reqId !== fetchReqIdRef.current) return;
        setEntries(bundle.entries);
        if (bundle.chain_verification) {
          const isValid = Boolean(bundle.chain_verification.valid);
          setVerifyStatus({
            valid: isValid,
            entries_checked: Number(bundle.chain_verification.entries_checked || bundle.entries.length),
            message:
              bundle.chain_verification.message ||
              (isValid
                ? 'Tenant audit hash chain verified'
                : `Hash chain mismatch at entry #${(bundle.chain_verification as Record<string, any>).first_broken_seq ?? '?'}`),
          });
        } else {
          const res = await verifyAudit();
          if (reqId !== fetchReqIdRef.current) return;
          setVerifyStatus(res);
        }
        return;
      }
      if (investigationId) {
        const data = await getAuditChain(investigationId);
        if (reqId !== fetchReqIdRef.current) return;
        setEntries(data);
        const res = await verifyAudit();
        if (reqId !== fetchReqIdRef.current) return;
        setVerifyStatus(res);
        return;
      }
      setEntries([]);
      const res = await verifyAudit();
      if (reqId !== fetchReqIdRef.current) return;
      setVerifyStatus(res);
    } catch (err) {
      if (reqId !== fetchReqIdRef.current) return;
      setVerifyStatus(null);
      setError(err instanceof Error ? err.message : 'Failed to load audit chain');
    } finally {
      if (reqId === fetchReqIdRef.current) {
        setLoading(false);
      }
    }
  }, [incidentId, investigationId]);

  const handleVerify = useCallback(async () => {
    const reqId = ++fetchReqIdRef.current;
    setVerifying(true);
    setError(null);
    try {
      if (incidentId) {
        const bundle = await getIncidentAuditBundle(incidentId);
        if (reqId !== fetchReqIdRef.current) return;
        setEntries(bundle.entries);
        if (bundle.chain_verification) {
          const isValid = Boolean(bundle.chain_verification.valid);
          setVerifyStatus({
            valid: isValid,
            entries_checked: Number(bundle.chain_verification.entries_checked || bundle.entries.length),
            message:
              bundle.chain_verification.message ||
              (isValid
                ? 'Tenant audit hash chain verified'
                : `Hash chain mismatch at entry #${(bundle.chain_verification as Record<string, any>).first_broken_seq ?? '?'}`),
          });
          return;
        }
      } else if (investigationId) {
        const data = await getAuditChain(investigationId);
        if (reqId !== fetchReqIdRef.current) return;
        setEntries(data);
      }
      const res = await verifyAudit();
      if (reqId !== fetchReqIdRef.current) return;
      setVerifyStatus(res);
    } catch (err: any) {
      if (reqId !== fetchReqIdRef.current) return;
      setVerifyStatus(null);
      setError(err?.message || 'Unable to reach audit verification endpoint');
    } finally {
      if (reqId === fetchReqIdRef.current) {
        setVerifying(false);
      }
    }
  }, [incidentId, investigationId]);

  useEffect(() => {
    if (!isOpen) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeBtnRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCloseRef.current();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      fetchReqIdRef.current += 1;
      setLoading(false);
      window.removeEventListener('keydown', onKey);
      previousFocusRef.current?.focus?.();
    };
  }, [isOpen]);

  useEffect(() => {
    if (isOpen) {
      fetchEntries();
    }
  }, [isOpen, fetchEntries]);

  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-[var(--cc-backdrop)] backdrop-blur-sm"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="audit-drawer-title"
    >
      <div
        className="w-full max-w-2xl bg-[var(--cc-surface)] border-l border-[var(--cc-border)] h-full flex flex-col shadow-[var(--cc-shadow-lg)] overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="p-5 border-b border-[var(--cc-border)] bg-[var(--cc-surface-alt)] flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-lg bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border border-[var(--cc-accent-border)]">
              <Link className="w-5 h-5" aria-hidden="true" />
            </div>
            <div>
              <h3 id="audit-drawer-title" className="font-semibold text-[var(--cc-text)] flex items-center gap-2 flex-wrap">
                Cryptographic Audit Ledger
                <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-[var(--cc-surface)] text-[var(--cc-accent-fg)] border border-[var(--cc-border)]">
                  SHA-256 CHAIN
                </span>
              </h3>
              <p className="text-xs text-[var(--cc-text-secondary)]">
                Redacted, append-only hash chain{incidentId ? ` for ${incidentId}` : ''}
              </p>
            </div>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={onClose}
            aria-label="Close audit ledger"
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:text-[var(--cc-text)] hover:bg-[var(--cc-surface)] transition-colors"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        {/* Verification Status Banner */}
        <div className="p-4 bg-[var(--cc-surface-alt)] border-b border-[var(--cc-border)] flex flex-wrap items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            {verifyStatus?.valid ? (
              <div className="flex items-center gap-2 text-xs font-semibold px-3 py-1.5 rounded-lg bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border border-[var(--cc-success-border)]">
                <ShieldCheck className="w-4 h-4" aria-hidden="true" />
                <span>Chain Verified Valid ({verifyStatus.entries_checked} Blocks)</span>
              </div>
            ) : verifyStatus ? (
              <div className="flex items-center gap-2 text-xs font-semibold px-3 py-1.5 rounded-lg bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border border-[var(--cc-danger-border)]">
                <ShieldAlert className="w-4 h-4" aria-hidden="true" />
                <span>Integrity Verification Failed: {verifyStatus.message}</span>
              </div>
            ) : error ? (
              <div className="flex items-center gap-2 text-xs font-semibold px-3 py-1.5 rounded-lg bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border border-[var(--cc-warning-border)]">
                <ShieldAlert className="w-4 h-4" aria-hidden="true" />
                <span>Audit Fetch Error (Chain Not Evaluated)</span>
              </div>
            ) : loading ? (
              <div className="text-xs text-[var(--cc-text-muted)]">Verifying chain integrity…</div>
            ) : (
              <div className="text-xs text-[var(--cc-text-muted)]">Verification status pending</div>
            )}
          </div>

          <button
            type="button"
            onClick={handleVerify}
            disabled={verifying || loading}
            className="min-h-[40px] flex items-center gap-1.5 text-xs font-medium px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-[var(--cc-text)] transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${verifying ? 'animate-spin text-[var(--cc-accent-fg)]' : ''}`} aria-hidden="true" />
            Re-verify Chain
          </button>
        </div>

        {/* Ledger Entries List */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {error && (
            <div className="p-3 rounded-lg bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)]">
              {error}
            </div>
          )}
          {loading ? (
            <div className="text-center py-12 text-[var(--cc-text-muted)] text-xs">Loading ledger entries…</div>
          ) : error && entries.length === 0 ? (
            <div className="text-center py-12 text-[var(--cc-text-muted)] text-xs">
              Unable to load ledger entries. Use Re-verify Chain to retry.
            </div>
          ) : entries.length === 0 ? (
            <div className="text-center py-12 text-[var(--cc-text-muted)] text-xs">No audit entries recorded yet</div>
          ) : (
            entries.map((entry) => {
              const isExpanded = expandedSeq === entry.seq;
              return (
                <div
                  key={entry.seq}
                  className="bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] rounded-xl p-3"
                >
                  <button
                    type="button"
                    aria-expanded={isExpanded}
                    className="w-full min-h-[44px] flex items-center justify-between text-left rounded-lg hover:bg-[var(--cc-surface)]/50 px-1 transition-colors"
                    onClick={() => setExpandedSeq(isExpanded ? null : entry.seq)}
                  >
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs font-bold px-2 py-0.5 rounded bg-[var(--cc-surface)] text-[var(--cc-accent-fg)] border border-[var(--cc-border)]">
                        #{entry.seq}
                      </span>
                      <span className="text-xs font-semibold text-[var(--cc-text)] uppercase tracking-wide">
                        {entry.step}
                      </span>
                    </div>

                    <div className="flex items-center gap-3 text-xs text-[var(--cc-text-muted)]">
                      <span className="flex items-center gap-1 text-[11px] font-mono">
                        <Clock className="w-3 h-3" aria-hidden="true" />
                        {new Date(entry.ts).toLocaleTimeString()}
                      </span>
                      {isExpanded ? <ChevronDown className="w-4 h-4" aria-hidden="true" /> : <ChevronRight className="w-4 h-4" aria-hidden="true" />}
                    </div>
                  </button>

                  <div className="mt-2 pt-2 border-t border-[var(--cc-border)] grid grid-cols-1 sm:grid-cols-2 gap-2 text-[10px] font-mono">
                    <div className="text-[var(--cc-text-muted)] truncate" title={entry.prev_hash}>
                      Prev: <span className="text-[var(--cc-text-secondary)]">{entry.prev_hash.slice(0, 16)}…</span>
                    </div>
                    <div className="text-[var(--cc-text-muted)] truncate" title={entry.hash}>
                      Hash: <span className="text-[var(--cc-accent-fg)]">{entry.hash.slice(0, 16)}…</span>
                    </div>
                  </div>

                  {isExpanded && (
                    <div className="mt-3 pt-2 border-t border-[var(--cc-border)] text-xs">
                      <pre className="bg-[var(--cc-code-bg)] p-2.5 rounded-lg border border-[var(--cc-border)] text-[11px] font-mono text-[var(--cc-text-secondary)] overflow-x-auto max-h-48">
                        <code>{JSON.stringify(entry.payload ?? entry.payload_summary ?? {}, null, 2)}</code>
                      </pre>
                    </div>
                  )}
                </div>
              );
            })
          )}
        </div>

        {/* Footer */}
        <div className="p-4 border-t border-[var(--cc-border)] bg-[var(--cc-surface-alt)] flex justify-between items-center text-xs text-[var(--cc-text-muted)]">
          <span>SHA-256 hash-chained audit records</span>
          <button
            type="button"
            onClick={onClose}
            className="min-h-[40px] px-4 py-1.5 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-[var(--cc-text)] text-xs font-medium transition-colors"
          >
            Close Ledger
          </button>
        </div>
      </div>
    </div>
  );
};
