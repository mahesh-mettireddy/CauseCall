import React from 'react';
import { TypedArtifact } from '../contracts';
import { EvidenceCard } from '../types';
import { EvidenceCardItem } from './EvidenceCardItem';
import { VerificationBadge } from './StatusBadges';
import {
  Activity,
  BookOpen,
  CheckCircle2,
  ChevronRight,
  ExternalLink,
  FileCode,
  FileText,
  FlaskConical,
  GitCommit,
  ShieldCheck,
  Terminal,
  XCircle,
} from 'lucide-react';

function sanitizeExternalUrl(url: unknown): string | null {
  if (typeof url !== 'string') return null;
  const trimmed = url.trim();
  if (/^https?:\/\//i.test(trimmed)) return trimmed;
  return null;
}

interface ArtifactCardProps {
  artifact: TypedArtifact;
  onInspectEvidence?: (card: EvidenceCard) => void;
  onJumpToInspector?: (tab: 'evidence' | 'trace' | 'receipts') => void;
}

export const ArtifactCard: React.FC<ArtifactCardProps> = ({
  artifact,
  onInspectEvidence,
  onJumpToInspector,
}) => {
  const data = artifact.data || {};

  if (artifact.kind === 'evidence_card') {
    if (data.card && typeof data.card === 'object' && onInspectEvidence) {
      return <EvidenceCardItem card={data.card as EvidenceCard} onInspect={onInspectEvidence} />;
    }
    const syntheticCard: EvidenceCard = {
      card_id: String(data.card_id || artifact.artifact_id),
      specialist: String(data.specialist || 'Verifier'),
      source_type: (data.source_type as EvidenceCard['source_type']) || 'log',
      pointer:
        (data.pointer as Record<string, any>) || {
          source_id: artifact.provenance_key || artifact.artifact_id,
        },
      snippet: String(data.snippet || artifact.summary || ''),
      claim: String(data.claim || artifact.title),
      stance: (data.stance as EvidenceCard['stance']) || 'supports',
      observed_at: String(data.observed_at || artifact.created_at),
      github_permalink: sanitizeExternalUrl(data.github_permalink) || undefined,
      verification: {
        status: data.status === 'dropped' ? 'dropped' : 'verified',
        reason: String(data.reason || artifact.summary),
        evidence_level: (data.evidence_level as any) || 'SOURCE_VALIDATED',
        provenance_key: artifact.provenance_key,
      },
    };
    return (
      <EvidenceCardItem
        card={syntheticCard}
        onInspect={onInspectEvidence || (() => onJumpToInspector?.('evidence'))}
      />
    );
  }

  if (artifact.kind === 'log_excerpt') {
    const entries = Array.isArray(data.entries) ? data.entries : data.logs || [];
    const snippet =
      typeof data.excerpt === 'string'
        ? data.excerpt
        : entries
            .slice(0, 6)
            .map((e: any) =>
              typeof e === 'string'
                ? e
                : `${e.timestamp || ''} [${e.level || 'INFO'}] ${e.service || ''} ${e.message || JSON.stringify(e)}`
            )
            .join('\n');
    return (
      <article className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Terminal className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
          </div>
          <VerificationBadge level={artifact.verification_level || 'verified'} />
        </div>
        <p className="text-xs text-[var(--cc-text-secondary)]">{artifact.summary}</p>
        {data.trace_id && (
          <div className="text-[11px] font-mono text-[var(--cc-text-muted)]">
            Trace: <span className="text-[var(--cc-accent-fg)]">{String(data.trace_id)}</span>
          </div>
        )}
        {snippet ? (
          <details className="group rounded-lg border border-[var(--cc-border)] bg-[var(--cc-surface-alt)] px-3 py-2 text-xs">
            <summary className="cursor-pointer select-none inline-flex items-center gap-1.5 font-medium text-[var(--cc-text-secondary)] hover:text-[var(--cc-text)]">
              <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" aria-hidden="true" />
              <span>Inspect log lines</span>
            </summary>
            <pre className="mt-2 p-2.5 rounded-lg bg-[var(--cc-code-bg)] border border-[var(--cc-border)] text-xs font-mono text-[var(--cc-text-secondary)] overflow-x-auto max-h-52">
              <code>{snippet}</code>
            </pre>
          </details>
        ) : null}
      </article>
    );
  }

  if (artifact.kind === 'code_diff') {
    const diffText = String(data.diff || data.snippet || artifact.summary);
    return (
      <article className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileCode className="w-4 h-4 text-[var(--cc-success-fg)]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
          </div>
          <VerificationBadge level={artifact.verification_level || 'verified'} />
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-[var(--cc-text-secondary)]">
          {data.path && (
            <span>
              File: <strong className="text-[var(--cc-text)]">{String(data.path)}</strong>
            </span>
          )}
          {data.sha && (
            <span className="inline-flex items-center gap-1 text-[var(--cc-accent-fg)]">
              <GitCommit className="w-3.5 h-3.5" aria-hidden="true" />
              {String(data.sha).slice(0, 12)}
            </span>
          )}
          {data.line_start !== undefined && (
            <span>
              L{String(data.line_start)}–L{String(data.line_end ?? data.line_start)}
            </span>
          )}
        </div>
        <details className="group rounded-lg border border-[var(--cc-border)] bg-[var(--cc-surface-alt)] px-3 py-2 text-xs">
          <summary className="cursor-pointer select-none inline-flex items-center gap-1.5 font-medium text-[var(--cc-text-secondary)] hover:text-[var(--cc-text)]">
            <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" aria-hidden="true" />
            <span>Code evidence excerpt</span>
          </summary>
          <pre className="mt-2 p-2.5 rounded-lg bg-[var(--cc-code-bg)] border border-[var(--cc-border)] text-xs font-mono text-[var(--cc-text-secondary)] overflow-x-auto max-h-56">
            <code>{diffText}</code>
          </pre>
        </details>
      </article>
    );
  }

  if (artifact.kind === 'runbook') {
    return (
      <article className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <BookOpen className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
          </div>
          <VerificationBadge level={artifact.verification_level || 'qualified'} />
        </div>
        <div className="text-[11px] font-mono text-[var(--cc-text-muted)] flex flex-wrap gap-3">
          {data.page_id && <span>Doc: {String(data.page_id)}</span>}
          {data.section && <span>Section: #{String(data.section)}</span>}
          {data.last_updated && <span>Updated: {String(data.last_updated)}</span>}
        </div>
        <p className="text-xs text-[var(--cc-text-secondary)] leading-relaxed bg-[var(--cc-surface-alt)] p-3 rounded-lg border border-[var(--cc-border)]">
          {String(data.content || artifact.summary)}
        </p>
      </article>
    );
  }

  if (artifact.kind === 'action_preview') {
    return (
      <article className="rounded-xl border border-[var(--cc-accent-border)] bg-[var(--cc-surface)] p-4 space-y-2">
        <div className="flex items-center justify-between gap-2 flex-wrap">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
          </div>
          <span className="text-[11px] font-mono px-2 py-0.5 rounded-md bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border border-[var(--cc-warning-border)]">
            Preview Only (No Effects Yet)
          </span>
        </div>
        <p className="text-xs text-[var(--cc-text-secondary)]">{artifact.summary}</p>
      </article>
    );
  }

  if (artifact.kind === 'external_receipt') {
    const safeUrl = sanitizeExternalUrl(data.external_url);
    const verified = Boolean(data.verified_via_get);
    return (
      <article className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-[var(--cc-success-fg)]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
          </div>
          <span
            className={`inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded-md border ${
              verified
                ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                : 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]'
            }`}
          >
            {verified ? (
              <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
            ) : (
              <Activity className="w-3.5 h-3.5" aria-hidden="true" />
            )}
            <span>{verified ? 'GET Verified' : String(data.status || 'Recorded')}</span>
          </span>
        </div>
        <p className="text-xs text-[var(--cc-text-secondary)]">{artifact.summary}</p>
        <div className="text-xs font-mono text-[var(--cc-text-secondary)] flex flex-wrap items-center justify-between gap-2 bg-[var(--cc-surface-alt)] p-2.5 rounded-lg border border-[var(--cc-border)]">
          <span>
            {String(data.provider || 'provider')} · {String(data.external_id || artifact.artifact_id)}
          </span>
          {safeUrl && (
            <a
              href={safeUrl}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-1 text-[var(--cc-accent-fg)] hover:underline underline-offset-2"
            >
              Open Receipt <ExternalLink className="w-3.5 h-3.5" aria-hidden="true" />
            </a>
          )}
        </div>
      </article>
    );
  }

  if (artifact.kind === 'regression_result') {
    const passed = Boolean(data.passed);
    const b = (data.before_outcome || {}) as Record<string, any>;
    const a = (data.after_outcome || {}) as Record<string, any>;
    return (
      <article className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FlaskConical className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
          </div>
          <span
            className={`inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md border ${
              passed
                ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                : 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]'
            }`}
          >
            {passed ? (
              <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
            ) : (
              <XCircle className="w-3.5 h-3.5" aria-hidden="true" />
            )}
            <span>{passed ? 'Regression Passed' : 'Regression Failed'}</span>
          </span>
        </div>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
          <div className="bg-[var(--cc-surface-alt)] border border-[var(--cc-danger-border)] rounded-lg p-2.5">
            <div className="font-mono text-[11px] text-[var(--cc-danger-fg)] font-semibold">
              Before: {String(b.status || 'FAILED')} ({String(b.artifact_id || 'bad')})
            </div>
            <div className="text-[var(--cc-text-secondary)] mt-0.5 font-mono text-[11px]">
              {String(b.error_code || 'Rejected')} · HTTP {String(b.http_status || '—')}
            </div>
          </div>
          <div className="bg-[var(--cc-surface-alt)] border border-[var(--cc-success-border)] rounded-lg p-2.5">
            <div className="font-mono text-[11px] text-[var(--cc-success-fg)] font-semibold">
              After: {String(a.status || 'COMPLETED')} ({String(a.artifact_id || 'fixed')})
            </div>
            <div className="text-[var(--cc-text-secondary)] mt-0.5 font-mono text-[11px]">
              Same input verified · HTTP {String(a.http_status || '200')}
            </div>
          </div>
        </div>
        <details className="group rounded-lg border border-[var(--cc-border)] bg-[var(--cc-surface-alt)] px-3 py-2 text-xs">
          <summary className="cursor-pointer select-none inline-flex items-center gap-1.5 font-medium text-[var(--cc-text-secondary)] hover:text-[var(--cc-text)]">
            <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" aria-hidden="true" />
            <span>Inspect regression suite output</span>
          </summary>
          <pre className="mt-2 p-2.5 rounded-lg bg-[var(--cc-code-bg)] border border-[var(--cc-border)] text-[11px] font-mono text-[var(--cc-text-secondary)] overflow-x-auto max-h-40 whitespace-pre-wrap">
            {artifact.summary}
          </pre>
        </details>
      </article>
    );
  }

  return (
    <article className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
          <h4 className="text-sm font-semibold text-[var(--cc-text)]">{artifact.title}</h4>
        </div>
        <span className="text-[11px] font-mono px-2 py-0.5 rounded-md bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)]">
          {artifact.kind}
        </span>
      </div>
      <p className="text-xs text-[var(--cc-text-secondary)]">{artifact.summary}</p>
      {Object.keys(data).length > 0 && (
        <details className="group rounded-lg border border-[var(--cc-border)] bg-[var(--cc-surface-alt)] px-3 py-2 text-xs">
          <summary className="cursor-pointer select-none inline-flex items-center gap-1.5 font-medium text-[var(--cc-text-secondary)] hover:text-[var(--cc-text)]">
            <ChevronRight className="w-3.5 h-3.5 transition-transform group-open:rotate-90" aria-hidden="true" />
            <span>Technical artifact details</span>
          </summary>
          <pre className="mt-2 p-2.5 rounded-lg bg-[var(--cc-code-bg)] border border-[var(--cc-border)] text-[11px] font-mono text-[var(--cc-text-secondary)] overflow-x-auto max-h-40">
            <code>{JSON.stringify(data, null, 2)}</code>
          </pre>
        </details>
      )}
    </article>
  );
};
