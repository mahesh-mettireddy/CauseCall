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

  const fetchEntries = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      if (incidentId) {
        const bundle = await getIncidentAuditBundle(incidentId);
        setEntries(bundle.entries);
        if (bundle.chain_verification) {
          setVerifyStatus({
            valid: Boolean(bundle.chain_verification.valid),
            entries_checked: Number(bundle.chain_verification.entries_checked || bundle.entries.length),
            message: bundle.chain_verification.message || 'Tenant audit hash chain verified',
          });
        }
        return;
      }
      if (investigationId) {
        const data = await getAuditChain(investigationId);
        setEntries(data);
        return;
      }
      setEntries([]);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to load audit chain');
    } finally {
      setLoading(false);
    }
  }, [incidentId, investigationId]);

  const handleVerify = useCallback(async () => {
    setVerifying(true);
    try {
      if (incidentId) {
        const bundle = await getIncidentAuditBundle(incidentId);
        if (bundle.chain_verification) {
          setVerifyStatus({
            valid: Boolean(bundle.chain_verification.valid),
            entries_checked: Number(bundle.chain_verification.entries_checked || bundle.entries.length),
            message: bundle.chain_verification.message || 'Tenant audit hash chain verified',
          });
          return;
        }
      }
      const res = await verifyAudit();
      setVerifyStatus(res);
    } catch (err: any) {
      setVerifyStatus({
        valid: false,
        entries_checked: entries.length,
        message: err?.message || 'Verification unavailable',
      });
    } finally {
      setVerifying(false);
    }
  }, [incidentId, entries.length]);

  useEffect(() => {
    if (!isOpen) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeBtnRef.current?.focus();
    fetchEntries();
    handleVerify();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
      previousFocusRef.current?.focus?.();
    };
  }, [isOpen, fetchEntries, handleVerify, onClose]);

  if (!isOpen) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex justify-end bg-black/70 backdrop-blur-sm"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="audit-drawer-title"
    >
      <div
        className="w-full max-w-2xl bg-[#18212E] border-l border-[#2A3649] h-full flex flex-col shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="p-5 border-b border-[#2A3649] bg-[#10151E]/90 flex items-center justify-between">
          <div className="flex items-center gap-3">
            <div className="p-2 rounded-lg bg-[#6366F1]/15 text-[#818CF8] border border-[#6366F1]/40">
              <Link className="w-5 h-5" aria-hidden="true" />
            </div>
            <div>
              <h3 id="audit-drawer-title" className="font-semibold text-slate-100 flex items-center gap-2 flex-wrap">
                Cryptographic Audit Ledger
                <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-[#10151E] text-[#818CF8] border border-[#6366F1]/30">
                  SHA-256 CHAIN
                </span>
              </h3>
              <p className="text-xs text-slate-300">
                Redacted, append-only hash chain{incidentId ? ` for ${incidentId}` : ''}
              </p>
            </div>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={onClose}
            aria-label="Close audit ledger"
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-300 hover:text-white hover:bg-slate-800 transition-colors"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        {/* Verification Status Banner */}
        <div className="p-4 bg-slate-950/40 border-b border-slate-800/80 flex items-center justify-between gap-3">
          <div className="flex items-center gap-2.5">
            {verifyStatus?.valid ? (
              <div className="flex items-center gap-2 text-xs font-semibold px-3 py-1.5 rounded-lg bg-emerald-950/60 text-emerald-300 border border-emerald-500/30">
                <ShieldCheck className="w-4 h-4 text-emerald-400" />
                <span>Chain Verified Valid ({verifyStatus.entries_checked} Blocks Checked)</span>
              </div>
            ) : verifyStatus ? (
              <div className="flex items-center gap-2 text-xs font-semibold px-3 py-1.5 rounded-lg bg-rose-950/60 text-rose-300 border border-rose-500/30">
                <ShieldAlert className="w-4 h-4 text-rose-400" />
                <span>Verification Failed: {verifyStatus.message}</span>
              </div>
            ) : (
              <div className="text-xs text-slate-400">Verifying chain integrity...</div>
            )}
          </div>

          <button
            type="button"
            onClick={handleVerify}
            disabled={verifying}
            className="min-h-[44px] flex items-center gap-1.5 text-xs font-medium px-3 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-100 transition-colors disabled:opacity-50"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${verifying ? 'animate-spin text-[#818CF8]' : ''}`} aria-hidden="true" />
            Re-verify Chain
          </button>
        </div>

        {/* Ledger Entries List */}
        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {error && (
            <div className="p-3 rounded-lg bg-rose-950/60 border border-rose-500/40 text-xs text-rose-200">
              {error}
            </div>
          )}
          {loading ? (
            <div className="text-center py-12 text-slate-300 text-xs">Loading ledger entries...</div>
          ) : entries.length === 0 ? (
            <div className="text-center py-12 text-slate-300 text-xs">No audit entries recorded yet</div>
          ) : (
            entries.map((entry) => {
              const isExpanded = expandedSeq === entry.seq;
              return (
                <div
                  key={entry.seq}
                  className="bg-slate-950/80 border border-slate-800 rounded-lg p-3 hover:border-slate-700 transition-colors"
                >
                  <div
                    className="flex items-center justify-between cursor-pointer"
                    onClick={() => setExpandedSeq(isExpanded ? null : entry.seq)}
                  >
                    <div className="flex items-center gap-2">
                      <span className="font-mono text-xs font-bold px-2 py-0.5 rounded bg-slate-800 text-teal-400 border border-slate-700">
                        #{entry.seq}
                      </span>
                      <span className="text-xs font-semibold text-slate-200 uppercase tracking-wide">
                        {entry.step}
                      </span>
                    </div>

                    <div className="flex items-center gap-3 text-xs text-slate-400">
                      <span className="flex items-center gap-1 text-[11px] font-mono">
                        <Clock className="w-3 h-3 text-slate-500" />
                        {new Date(entry.ts).toLocaleTimeString()}
                      </span>
                      {isExpanded ? <ChevronDown className="w-4 h-4" /> : <ChevronRight className="w-4 h-4" />}
                    </div>
                  </div>

                  {/* Hash info */}
                  <div className="mt-2 pt-2 border-t border-slate-850 grid grid-cols-1 sm:grid-cols-2 gap-2 text-[10px] font-mono">
                    <div className="text-slate-500 truncate" title={entry.prev_hash}>
                      Prev: <span className="text-slate-400">{entry.prev_hash.slice(0, 16)}...</span>
                    </div>
                    <div className="text-slate-500 truncate" title={entry.hash}>
                      Hash: <span className="text-teal-400">{entry.hash.slice(0, 16)}...</span>
                    </div>
                  </div>

                  {/* Expanded Payload */}
                  {isExpanded && (
                    <div className="mt-3 pt-2 border-t border-slate-800 text-xs">
                      <div className="text-[10px] uppercase font-semibold text-slate-500 mb-1">
                        Payload Summary:
                      </div>
                      <pre className="bg-slate-900 p-2.5 rounded border border-slate-800 text-[11px] font-mono text-slate-300 overflow-x-auto max-h-48">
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
        <div className="p-4 border-t border-[#2A3649] bg-[#10151E]/90 flex justify-between items-center text-xs text-slate-300">
           <span>SHA-256 hash-chained audit records</span>
          <button
            type="button"
            onClick={onClose}
            className="min-h-[44px] px-4 py-1.5 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-100 text-xs font-medium transition-colors"
          >
            Close Ledger
          </button>
        </div>
      </div>
    </div>
  );
};
