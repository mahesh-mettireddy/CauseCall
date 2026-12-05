import React, { useEffect, useRef } from 'react';
import { EvidenceCard } from '../types';
import { ExternalLink, X, CheckCircle, XCircle, FileCode, Tag } from 'lucide-react';

interface ProofModalProps {
  card: EvidenceCard | null;
  onClose: () => void;
}

export const ProofModal: React.FC<ProofModalProps> = ({ card, onClose }) => {
  const closeBtnRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    if (!card) return;
    previousFocusRef.current = document.activeElement as HTMLElement | null;
    closeBtnRef.current?.focus();
    const handleKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => {
      window.removeEventListener('keydown', handleKeyDown);
      previousFocusRef.current?.focus?.();
    };
  }, [card, onClose]);

  if (!card) return null;

  const isVerified = card.verification?.status === 'verified';
  const isDropped = card.verification?.status === 'dropped';
  const safePermalink =
    card.github_permalink && /^https?:\/\//i.test(card.github_permalink)
      ? card.github_permalink
      : undefined;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="proof-modal-title"
    >
      <div
        className="bg-[#18212E] border border-[#2A3649] rounded-xl max-w-2xl w-full max-h-[90vh] flex flex-col shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-6 py-4 border-b border-[#2A3649] flex items-center justify-between bg-[#10151E]/80">
          <div className="flex items-center gap-3 flex-wrap">
            <span
              id="proof-modal-title"
              className="font-mono text-xs px-2.5 py-1 rounded bg-[#10151E] text-[#818CF8] border border-[#6366F1]/40"
            >
              {card.card_id}
            </span>
            <div className="flex items-center gap-2">
              {isVerified && (
                <span className="flex items-center gap-1.5 text-xs font-semibold px-2.5 py-0.5 rounded-full bg-emerald-950/90 text-emerald-300 border border-emerald-500/40">
                  <CheckCircle className="w-3.5 h-3.5" aria-hidden="true" /> VERIFIED EVIDENCE
                </span>
              )}
              {isDropped && (
                <span className="flex items-center gap-1.5 text-xs font-semibold px-2.5 py-0.5 rounded-full bg-rose-950/90 text-rose-300 border border-rose-500/40">
                  <XCircle className="w-3.5 h-3.5" aria-hidden="true" /> DROPPED / UNVERIFIED
                </span>
              )}
              {!isVerified && !isDropped && (
                <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-slate-800 text-slate-300">
                  PENDING VERIFICATION
                </span>
              )}
            </div>
          </div>
          <button
            ref={closeBtnRef}
            type="button"
            onClick={onClose}
            aria-label="Close proof inspector"
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-300 hover:text-white hover:bg-slate-800 transition-colors"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        {/* Content Body */}
        <div className="p-6 overflow-y-auto space-y-5 text-sm">
          {/* Claim */}
          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-slate-400 mb-1">
              Extracted Claim
            </h4>
            <p className="text-slate-100 font-medium leading-relaxed bg-slate-800/50 p-3 rounded-lg border border-slate-800">
              {card.claim}
            </p>
          </div>

          {/* Verification Assertion, Evidentiary Tier & Provenance Key (Always visible for verified/dropped cards) */}
          {(isVerified || isDropped || card.verification?.reason || card.verification?.evidence_level || card.verification?.provenance_key) && (
            <div className={`p-3 rounded-lg border ${isVerified ? 'bg-emerald-950/30 border-emerald-800/50 text-emerald-200' : 'bg-rose-950/30 border-rose-800/50 text-rose-200'}`}>
              <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
                <span className="font-semibold text-xs uppercase tracking-wide">
                  {isVerified ? 'Verifier Assertion & Evidentiary Tier' : 'Drop Reason (Hallucination / Staleness Deflection)'}
                </span>
                {card.verification?.evidence_level && (
                  <span className="font-mono text-[10px] font-bold px-2 py-0.5 rounded bg-slate-950 text-teal-300 border border-teal-500/40">
                    TIER: {card.verification.evidence_level}
                  </span>
                )}
              </div>
              <p className="text-xs leading-normal">
                {card.verification?.reason || (isVerified ? 'Deterministically verified against pinned source adapter.' : 'Dropped by deterministic verifier.')}
              </p>
              {card.verification?.provenance_key && (
                <div className="mt-1.5 pt-1.5 border-t border-emerald-800/40 text-[11px] font-mono text-teal-300/90">
                  Deduplication Provenance Key: <span className="text-slate-200">{card.verification.provenance_key}</span>
                </div>
              )}
              {(card.pointer?.sha || card.pointer?.line_start !== undefined) && (
                <div className="mt-1.5 pt-1.5 border-t border-emerald-800/40 text-[11px] font-mono text-slate-300 flex flex-wrap gap-3">
                  {card.pointer?.sha && (
                    <span>Commit SHA: <strong className="text-teal-300">{String(card.pointer.sha)}</strong></span>
                  )}
                  {card.pointer?.line_start !== undefined && (
                    <span>Line Range: <strong className="text-teal-300">L{String(card.pointer.line_start)}–L{String(card.pointer.line_end ?? card.pointer.line_start)}</strong></span>
                  )}
                </div>
              )}
              {card.verification?.limitations && (
                <div className="mt-2 pt-1.5 border-t border-emerald-800/40 text-[11px] text-amber-200/90 space-y-0.5">
                  <span className="font-semibold uppercase text-[10px] text-amber-300 block">
                    Evidentiary Scope &amp; Limitations:
                  </span>
                  <div>• {card.verification.limitations}</div>
                </div>
              )}
            </div>
          )}

          {/* Metadata badges */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <div className="bg-slate-950 p-2.5 rounded-lg border border-slate-800">
              <span className="text-[10px] uppercase text-slate-500 block">Specialist</span>
              <span className="font-semibold text-slate-300">{card.specialist}</span>
            </div>
            <div className="bg-slate-950 p-2.5 rounded-lg border border-slate-800">
              <span className="text-[10px] uppercase text-slate-500 block">Source Type</span>
              <span className="font-mono text-slate-300 flex items-center gap-1">
                <Tag className="w-3 h-3 text-teal-400" />
                {card.source_type}
              </span>
            </div>
            <div className="bg-slate-950 p-2.5 rounded-lg border border-slate-800">
              <span className="text-[10px] uppercase text-slate-500 block">Stance</span>
              <span className={`font-semibold capitalize ${card.stance === 'supports' ? 'text-teal-400' : card.stance === 'contradicts' ? 'text-rose-400' : 'text-slate-400'}`}>
                {card.stance}
              </span>
            </div>
            <div className="bg-slate-950 p-2.5 rounded-lg border border-slate-800">
              <span className="text-[10px] uppercase text-slate-500 block">Observed At</span>
              <span className="text-xs text-slate-400 font-mono truncate block" title={card.observed_at}>
                {card.observed_at || 'N/A'}
              </span>
            </div>
          </div>

          {/* Visual Screenshot Preview (for multimodal visual evidence cards) */}
          {(card.source_type === 'visual' || card.pointer?.image_url) && (
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-teal-400 block mb-1.5">
                Multimodal Visual Evidence Attachment (Gemini 2.5 Flash Vision OCR)
              </span>
              <div className="bg-slate-950 p-3 rounded-lg border border-teal-500/30 overflow-hidden">
                <img
                  src={card.pointer?.image_url || `/api/bundles/S06/attachments/${card.pointer?.filename || 'screenshot.png'}`}
                  alt="Customer attached error screenshot"
                  className="w-full max-h-64 object-contain rounded border border-slate-800"
                />
              </div>
            </div>
          )}

          {/* Code/Log Snippet */}
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-400 flex items-center gap-1.5">
                <FileCode className="w-4 h-4 text-teal-400" /> Grounded Evidentiary Snippet
              </span>
              {safePermalink && (
                <a
                  href={safePermalink}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="text-xs text-[#818CF8] hover:text-indigo-200 flex items-center gap-1 underline underline-offset-2"
                >
                  GitHub Permalink <ExternalLink className="w-3 h-3" aria-hidden="true" />
                </a>
              )}
            </div>
            <pre className="p-3.5 bg-slate-950 rounded-lg text-xs font-mono text-slate-300 overflow-x-auto border border-slate-800/80 leading-relaxed max-h-56">
              <code>{card.snippet || '// No snippet text captured'}</code>
            </pre>
          </div>

          {/* Pointer Structure */}
          {card.pointer && Object.keys(card.pointer).length > 0 && (
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-slate-400 block mb-1">
                Deterministic Evidentiary Pointer
              </span>
              <div className="bg-slate-950 p-3 rounded-lg border border-slate-800/80 text-xs font-mono text-slate-400">
                {Object.entries(card.pointer).map(([k, v]) => (
                  <div key={k} className="flex gap-2 py-0.5">
                    <span className="text-slate-500 min-w-24">{k}:</span>
                    <span className="text-teal-300 break-all">{String(v)}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-6 py-3 border-t border-[#2A3649] flex justify-end bg-[#10151E]/80">
          <button
            type="button"
            onClick={onClose}
            className="min-h-[44px] px-4 py-2 rounded-lg bg-slate-800 hover:bg-slate-700 text-slate-100 text-xs font-medium transition-colors"
          >
            Close Inspector
          </button>
        </div>
      </div>
    </div>
  );
};
