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
      className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--cc-backdrop)] backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="proof-modal-title"
    >
      <div
        className="bg-[var(--cc-surface)] border border-[var(--cc-border)] rounded-2xl max-w-2xl w-full max-h-[90vh] flex flex-col shadow-[var(--cc-shadow-lg)] overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        {/* Header */}
        <div className="px-6 py-4 border-b border-[var(--cc-border)] flex items-center justify-between bg-[var(--cc-surface-alt)]">
          <div className="flex items-center gap-3 flex-wrap">
            <span
              id="proof-modal-title"
              className="font-mono text-xs px-2.5 py-1 rounded-md bg-[var(--cc-surface)] text-[var(--cc-accent-fg)] border border-[var(--cc-accent-border)]"
            >
              {card.card_id}
            </span>
            <div className="flex items-center gap-2">
              {isVerified && (
                <span className="flex items-center gap-1.5 text-xs font-semibold px-2.5 py-0.5 rounded-full bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border border-[var(--cc-success-border)]">
                  <CheckCircle className="w-3.5 h-3.5" aria-hidden="true" /> VERIFIED EVIDENCE
                </span>
              )}
              {isDropped && (
                <span className="flex items-center gap-1.5 text-xs font-semibold px-2.5 py-0.5 rounded-full bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border border-[var(--cc-danger-border)]">
                  <XCircle className="w-3.5 h-3.5" aria-hidden="true" /> DROPPED / UNVERIFIED
                </span>
              )}
              {!isVerified && !isDropped && (
                <span className="text-xs font-semibold px-2.5 py-0.5 rounded-full bg-[var(--cc-surface)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)]">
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
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:text-[var(--cc-text)] hover:bg-[var(--cc-surface)] transition-colors"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        {/* Content Body */}
        <div className="p-6 overflow-y-auto space-y-5 text-sm">
          {/* Claim */}
          <div>
            <h4 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)] mb-1">
              Extracted Claim
            </h4>
            <p className="text-[var(--cc-text)] font-medium leading-relaxed bg-[var(--cc-surface-alt)] p-3 rounded-lg border border-[var(--cc-border)]">
              {card.claim}
            </p>
          </div>

          {(isVerified || isDropped || card.verification?.reason || card.verification?.evidence_level || card.verification?.provenance_key) && (
            <div
              className={`p-3 rounded-lg border ${
                isVerified
                  ? 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)] text-[var(--cc-text)]'
                  : isDropped
                    ? 'bg-[var(--cc-danger-soft)] border-[var(--cc-danger-border)] text-[var(--cc-text)]'
                    : 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)] text-[var(--cc-text)]'
              }`}
            >
              <div className="flex flex-wrap items-center justify-between gap-2 mb-1">
                <span
                  className={`font-semibold text-xs uppercase tracking-wide ${
                    isVerified
                      ? 'text-[var(--cc-success-fg)]'
                      : isDropped
                        ? 'text-[var(--cc-danger-fg)]'
                        : 'text-[var(--cc-text-secondary)]'
                  }`}
                >
                  {isVerified
                    ? 'Verifier Assertion & Evidentiary Tier'
                    : isDropped
                      ? 'Drop Reason'
                      : 'Verification Metadata'}
                </span>
                {card.verification?.evidence_level && (
                  <span className="font-mono text-[10px] font-bold px-2 py-0.5 rounded bg-[var(--cc-surface)] text-[var(--cc-accent-fg)] border border-[var(--cc-border)]">
                    TIER: {card.verification.evidence_level}
                  </span>
                )}
              </div>
              <p className="text-xs leading-normal text-[var(--cc-text-secondary)]">
                {card.verification?.reason || (isVerified ? 'Deterministically verified against pinned source adapter.' : 'Dropped by deterministic verifier.')}
              </p>
              {card.verification?.provenance_key && (
                <div className="mt-1.5 pt-1.5 border-t border-[var(--cc-border)] text-[11px] font-mono text-[var(--cc-accent-fg)]">
                  Provenance Key: <span className="text-[var(--cc-text)]">{card.verification.provenance_key}</span>
                </div>
              )}
              {(card.pointer?.sha || card.pointer?.line_start !== undefined) && (
                <div className="mt-1.5 pt-1.5 border-t border-[var(--cc-border)] text-[11px] font-mono text-[var(--cc-text-secondary)] flex flex-wrap gap-3">
                  {card.pointer?.sha && (
                    <span>Commit SHA: <strong className="text-[var(--cc-text)]">{String(card.pointer.sha)}</strong></span>
                  )}
                  {card.pointer?.line_start !== undefined && (
                    <span>Line Range: <strong className="text-[var(--cc-text)]">L{String(card.pointer.line_start)}–L{String(card.pointer.line_end ?? card.pointer.line_start)}</strong></span>
                  )}
                </div>
              )}
              {card.verification?.limitations && (
                <div className="mt-2 pt-1.5 border-t border-[var(--cc-border)] text-[11px] text-[var(--cc-warning-fg)] space-y-0.5">
                  <span className="font-semibold uppercase text-[10px] block">Scope &amp; Limitations:</span>
                  <div>• {card.verification.limitations}</div>
                </div>
              )}
            </div>
          )}

          {/* Metadata badges */}
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
            <div className="bg-[var(--cc-surface-alt)] p-2.5 rounded-lg border border-[var(--cc-border)]">
              <span className="text-[10px] uppercase text-[var(--cc-text-muted)] block">Specialist</span>
              <span className="font-semibold text-[var(--cc-text)]">{card.specialist}</span>
            </div>
            <div className="bg-[var(--cc-surface-alt)] p-2.5 rounded-lg border border-[var(--cc-border)]">
              <span className="text-[10px] uppercase text-[var(--cc-text-muted)] block">Source Type</span>
              <span className="font-mono text-[var(--cc-text)] flex items-center gap-1">
                <Tag className="w-3 h-3 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                {card.source_type}
              </span>
            </div>
            <div className="bg-[var(--cc-surface-alt)] p-2.5 rounded-lg border border-[var(--cc-border)]">
              <span className="text-[10px] uppercase text-[var(--cc-text-muted)] block">Stance</span>
              <span className={`font-semibold capitalize ${card.stance === 'supports' ? 'text-[var(--cc-success-fg)]' : card.stance === 'contradicts' ? 'text-[var(--cc-danger-fg)]' : 'text-[var(--cc-text-muted)]'}`}>
                {card.stance}
              </span>
            </div>
            <div className="bg-[var(--cc-surface-alt)] p-2.5 rounded-lg border border-[var(--cc-border)]">
              <span className="text-[10px] uppercase text-[var(--cc-text-muted)] block">Observed At</span>
              <span className="text-xs text-[var(--cc-text-muted)] font-mono truncate block" title={card.observed_at}>
                {card.observed_at || 'N/A'}
              </span>
            </div>
          </div>

          {(card.source_type === 'visual' || card.pointer?.image_url) && (
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-accent-fg)] block mb-1.5">
                Visual Evidence Attachment
              </span>
              <div className="bg-[var(--cc-surface-alt)] p-3 rounded-lg border border-[var(--cc-border)] overflow-hidden">
                <img
                  src={card.pointer?.image_url || `/api/bundles/S06/attachments/${card.pointer?.filename || 'screenshot.png'}`}
                  alt="Attached incident evidence preview"
                  onError={(e) => {
                    e.currentTarget.style.display = 'none';
                    const fallback = e.currentTarget.nextElementSibling as HTMLElement | null;
                    if (fallback) fallback.style.display = 'block';
                  }}
                  className="w-full max-h-64 object-contain rounded border border-[var(--cc-border)]"
                />
                <div style={{ display: 'none' }} className="text-xs text-[var(--cc-text-muted)] py-4 text-center">
                  Preview image unavailable for {String(card.pointer?.filename || 'attachment')}.
                </div>
              </div>
            </div>
          )}

          {/* Code/Log Snippet */}
          <div>
            <div className="flex items-center justify-between mb-1.5">
              <span className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)] flex items-center gap-1.5">
                <FileCode className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" /> Grounded Evidentiary Snippet
              </span>
              {safePermalink && (
                <a
                  href={safePermalink}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="text-xs text-[var(--cc-accent-fg)] hover:underline flex items-center gap-1 underline-offset-2"
                >
                  GitHub Permalink <ExternalLink className="w-3 h-3" aria-hidden="true" />
                </a>
              )}
            </div>
            <pre className="p-3.5 bg-[var(--cc-code-bg)] rounded-lg text-xs font-mono text-[var(--cc-text-secondary)] overflow-x-auto border border-[var(--cc-border)] leading-relaxed max-h-56">
              <code>{card.snippet || '// No snippet text captured'}</code>
            </pre>
          </div>

          {/* Pointer Structure */}
          {card.pointer && Object.keys(card.pointer).length > 0 && (
            <div>
              <span className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)] block mb-1">
                Deterministic Evidentiary Pointer
              </span>
              <div className="bg-[var(--cc-code-bg)] p-3 rounded-lg border border-[var(--cc-border)] text-xs font-mono text-[var(--cc-text-secondary)]">
                {Object.entries(card.pointer).map(([k, v]) => (
                  <div key={k} className="flex gap-2 py-0.5">
                    <span className="text-[var(--cc-text-muted)] min-w-24">{k}:</span>
                    <span className="text-[var(--cc-accent-fg)] break-all">{String(v)}</span>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>

        {/* Footer */}
        <div className="px-6 py-3 border-t border-[var(--cc-border)] flex justify-end bg-[var(--cc-surface-alt)]">
          <button
            type="button"
            onClick={onClose}
            className="min-h-[40px] px-4 py-2 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-[var(--cc-text)] text-xs font-medium transition-colors"
          >
            Close Inspector
          </button>
        </div>
      </div>
    </div>
  );
};
