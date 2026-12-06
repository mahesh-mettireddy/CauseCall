import React from 'react';
import { EvidenceCard } from '../types';
import {
  CheckCircle2,
  XCircle,
  Search,
  FileCode,
  AlertTriangle,
  Terminal,
  BookOpen,
  Database,
  Image as ImageIcon,
  History,
  Sparkles,
} from 'lucide-react';

interface EvidenceCardItemProps {
  card: EvidenceCard;
  isPrimaryCitation?: boolean;
  onInspect: (card: EvidenceCard) => void;
}

export const EvidenceCardItem: React.FC<EvidenceCardItemProps> = ({
  card,
  isPrimaryCitation = false,
  onInspect,
}) => {
  const isVerified = card.verification?.status === 'verified';
  const isDropped = card.verification?.status === 'dropped';
  const evLevel = card.verification?.evidence_level;

  const evidenceLevelBadges: Record<string, { label: string; class: string }> = {
    CAUSE_REPRODUCED: {
      label: 'CAUSE REPRODUCED',
      class: 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]',
    },
    CLAIM_SUPPORTED: {
      label: 'CLAIM SUPPORTED',
      class: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
    },
    SOURCE_VALIDATED: {
      label: 'SOURCE VALIDATED',
      class: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
    },
  };

  const stanceBadges: Record<string, { label: string; class: string }> = {
    supports: {
      label: 'SUPPORTS',
      class: 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]',
    },
    contradicts: {
      label: 'CONTRADICTS',
      class: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
    },
    context: {
      label: 'CONTEXT',
      class: 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border-[var(--cc-border)]',
    },
  };

  const sourceMeta: Record<string, { label: string; icon: React.ComponentType<{ className?: string }>; color: string }> = {
    code: { label: 'GIT CODE', icon: FileCode, color: 'text-[var(--cc-success-fg)]' },
    log: { label: 'LOG', icon: Terminal, color: 'text-[var(--cc-accent-fg)]' },
    doc: { label: 'RUNBOOK', icon: BookOpen, color: 'text-[var(--cc-accent-fg)]' },
    record: { label: 'LEDGER', icon: Database, color: 'text-[var(--cc-warning-fg)]' },
    visual: { label: 'VISUAL', icon: ImageIcon, color: 'text-[var(--cc-accent-fg)]' },
    ticket: { label: 'HISTORY', icon: History, color: 'text-[var(--cc-accent-fg)]' },
  };

  const stance = stanceBadges[card.stance] || {
    label: card.stance,
    class: 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border-[var(--cc-border)]',
  };
  const src = sourceMeta[card.source_type] || {
    label: card.source_type.toUpperCase(),
    icon: FileCode,
    color: 'text-[var(--cc-text-muted)]',
  };
  const SrcIcon = src.icon;
  const evBadge = evLevel ? evidenceLevelBadges[evLevel] : undefined;

  const proofLabel =
    card.source_type === 'code' && card.pointer?.path
      ? `${card.pointer.path}:${card.pointer.line_start || '?'}@${String(card.pointer.sha || '').slice(0, 8)}`
      : card.source_type === 'log' && card.pointer?.log_id
        ? `${card.pointer.log_id} (${card.pointer.service || 'service'})`
        : card.source_type === 'doc' && card.pointer?.page_id
          ? `${card.pointer.page_id}#${card.pointer.section || 'doc'}`
          : card.source_type === 'record' && (card.pointer?.id || card.pointer?.transfer_id)
            ? `${card.pointer.id || card.pointer.transfer_id} [${card.pointer.field || 'record'}]`
            : card.source_type === 'visual' && card.pointer?.filename
              ? `${card.pointer.filename} (Vision OCR)`
              : card.pointer?.ke_id || card.pointer?.issue_id || card.pointer?.change_id || card.card_id;

  return (
    <div
      role="button"
      tabIndex={0}
      onClick={() => onInspect(card)}
      onKeyDown={(e) => {
        if (e.key === 'Enter' || e.key === ' ') {
          e.preventDefault();
          onInspect(card);
        }
      }}
      aria-label={`Inspect evidence card ${card.card_id}: ${card.claim}`}
      className={`group cursor-pointer rounded-xl border p-3.5 transition-colors duration-150 flex flex-col justify-between focus-visible:outline-none ${
        isPrimaryCitation
          ? 'bg-[var(--cc-surface)] border-[var(--cc-accent-border)]'
          : isDropped
            ? 'bg-[var(--cc-surface-alt)] border-[var(--cc-danger-border)]'
            : 'bg-[var(--cc-surface)] border-[var(--cc-border)] hover:border-[var(--cc-accent-border)]'
      }`}
    >
      <div>
        <div className="flex items-center justify-between gap-2 mb-2">
          <div className="flex items-center gap-1.5 flex-wrap">
            <span className="font-mono text-[10px] font-bold px-1.5 py-0.5 rounded bg-[var(--cc-surface-alt)] text-[var(--cc-text)] border border-[var(--cc-border)]">
              {card.card_id}
            </span>
            <span className="flex items-center gap-1 text-[10px] font-mono font-semibold px-2 py-0.5 rounded bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)]">
              <SrcIcon className={`w-3 h-3 ${src.color}`} aria-hidden="true" />
              {src.label}
            </span>
            <span className={`text-[9px] font-mono font-bold px-1.5 py-0.5 rounded border ${stance.class}`}>
              {stance.label}
            </span>
            {isPrimaryCitation && (
              <span className="flex items-center gap-1 text-[9px] font-mono font-bold px-1.5 py-0.5 rounded bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border border-[var(--cc-accent-border)]">
                <Sparkles className="w-2.5 h-2.5" aria-hidden="true" /> ROOT-CAUSE PROOF
              </span>
            )}
          </div>

          <div className="shrink-0">
            {isVerified ? (
              <span
                className={`flex items-center gap-1 text-[10px] font-mono font-bold px-2 py-0.5 rounded-md border ${
                  evBadge
                    ? evBadge.class
                    : 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                }`}
              >
                <CheckCircle2 className="w-3 h-3" aria-hidden="true" />
                {evBadge ? evBadge.label : 'VERIFIED'}
              </span>
            ) : isDropped ? (
              <span className="flex items-center gap-1 text-[10px] font-mono font-bold px-2 py-0.5 rounded-md bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border border-[var(--cc-danger-border)]">
                <XCircle className="w-3 h-3" aria-hidden="true" /> DROPPED
              </span>
            ) : (
              <span className="text-[10px] font-mono text-[var(--cc-text-muted)] bg-[var(--cc-surface-alt)] px-2 py-0.5 rounded-md border border-[var(--cc-border)]">
                PENDING
              </span>
            )}
          </div>
        </div>

        <p className="text-xs font-medium text-[var(--cc-text)] mb-2 leading-relaxed">{card.claim}</p>

        {card.snippet && (
          <div className="bg-[var(--cc-code-bg)] p-2 rounded-lg border border-[var(--cc-border)] mb-2">
            <pre className="text-[11px] font-mono text-[var(--cc-text-secondary)] line-clamp-2 overflow-hidden whitespace-pre-wrap">
              <code>{card.snippet}</code>
            </pre>
          </div>
        )}

        {isDropped && card.verification?.reason && (
          <div className="flex items-start gap-1.5 text-[11px] text-[var(--cc-danger-fg)] bg-[var(--cc-danger-soft)] p-2 rounded-lg border border-[var(--cc-danger-border)] mb-2">
            <AlertTriangle className="w-3.5 h-3.5 shrink-0 mt-0.5" aria-hidden="true" />
            <span>
              <strong>Verifier Rejected:</strong> {card.verification.reason}
            </span>
          </div>
        )}
      </div>

      <div className="pt-2 mt-1 border-t border-[var(--cc-border)] flex items-center justify-between gap-2 text-xs">
        <div className="text-[10px] font-mono text-[var(--cc-accent-fg)] truncate" title={proofLabel}>
          {proofLabel}
        </div>
        <span className="flex items-center gap-1 text-[10px] font-mono font-semibold text-[var(--cc-text-secondary)] group-hover:text-[var(--cc-accent-fg)] bg-[var(--cc-surface-alt)] px-2 py-1 rounded border border-[var(--cc-border)] shrink-0">
          <Search className="w-3 h-3" aria-hidden="true" /> Inspect Proof
        </span>
      </div>
    </div>
  );
};
