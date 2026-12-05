import React from 'react';
import { TypedArtifact } from '../contracts';
import { EvidenceCard } from '../types';
import { EvidenceCardItem } from './EvidenceCardItem';
import { VerificationBadge } from './StatusBadges';
import {
  Activity,
  BookOpen,
  CheckCircle2,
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

  // 1. evidence_card — reuse EvidenceCardItem when shape matches, else safe summary
  if (artifact.kind === 'evidence_card') {
    if (data.card && typeof data.card === 'object' && onInspectEvidence) {
      return <EvidenceCardItem card={data.card as EvidenceCard} onInspect={onInspectEvidence} />;
    }
    const syntheticCard: EvidenceCard = {
      card_id: String(data.card_id || artifact.artifact_id),
      specialist: String(data.specialist || 'Verifier'),
      source_type: (data.source_type as EvidenceCard['source_type']) || 'log',
      pointer: (data.pointer as Record<string, any>) || { source_id: artifact.provenance_key || artifact.artifact_id },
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

  // 2. log_excerpt
  if (artifact.kind === 'log_excerpt') {
    const entries = Array.isArray(data.entries) ? data.entries : data.logs || [];
    const snippet = typeof data.excerpt === 'string' ? data.excerpt : JSON.stringify(entries.slice(0, 6), null, 2);
    return (
      <article className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <Terminal className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
          </div>
          <VerificationBadge level={artifact.verification_level || 'verified'} />
        </div>
        <p className="text-xs text-slate-300">{artifact.summary}</p>
        {data.trace_id && (
          <div className="text-[11px] font-mono text-slate-300">
            Trace: <span className="text-[#818CF8]">{String(data.trace_id)}</span>
          </div>
        )}
        <pre className="p-3 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs font-mono text-slate-200 overflow-x-auto max-h-52">
          <code>{snippet}</code>
        </pre>
      </article>
    );
  }

  // 3. code_diff
  if (artifact.kind === 'code_diff') {
    const diffText = String(data.diff || data.snippet || artifact.summary);
    return (
      <article className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileCode className="w-4 h-4 text-[#22C55E]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
          </div>
          <VerificationBadge level={artifact.verification_level || 'verified'} />
        </div>
        <div className="flex flex-wrap items-center gap-3 text-[11px] font-mono text-slate-300">
          {data.path && <span>File: <strong className="text-slate-100">{String(data.path)}</strong></span>}
          {data.sha && (
            <span className="inline-flex items-center gap-1 text-[#818CF8]">
              <GitCommit className="w-3.5 h-3.5" aria-hidden="true" />
              {String(data.sha).slice(0, 12)}
            </span>
          )}
          {data.line_start !== undefined && (
            <span>L{String(data.line_start)}–L{String(data.line_end ?? data.line_start)}</span>
          )}
        </div>
        <pre className="p-3 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs font-mono text-slate-200 overflow-x-auto max-h-56">
          <code>{diffText}</code>
        </pre>
      </article>
    );
  }

  // 4. runbook
  if (artifact.kind === 'runbook') {
    return (
      <article className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <BookOpen className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
          </div>
          <VerificationBadge level={artifact.verification_level || 'qualified'} />
        </div>
        <div className="text-[11px] font-mono text-slate-300 flex flex-wrap gap-3">
          {data.page_id && <span>Doc: {String(data.page_id)}</span>}
          {data.section && <span>Section: #{String(data.section)}</span>}
          {data.last_updated && <span>Updated: {String(data.last_updated)}</span>}
        </div>
        <p className="text-xs text-slate-200 leading-relaxed bg-[#10151E] p-3 rounded-lg border border-[#2A3649]">
          {String(data.content || artifact.summary)}
        </p>
      </article>
    );
  }

  // 5. action_preview
  if (artifact.kind === 'action_preview') {
    return (
      <article className="rounded-xl border border-[#6366F1]/50 bg-[#18212E] p-4 space-y-2">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
          </div>
          <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-amber-950/90 text-amber-200 border border-[#F59E0B]/50">
            Proposal Preview (No Effects Yet)
          </span>
        </div>
        <p className="text-xs text-slate-300">{artifact.summary}</p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs font-mono bg-[#10151E] p-3 rounded-lg border border-[#2A3649]">
          {Object.entries(data).slice(0, 8).map(([k, v]) => (
            <div key={k} className="truncate">
              <span className="text-slate-400">{k}: </span>
              <span className="text-slate-100">{typeof v === 'object' ? JSON.stringify(v) : String(v)}</span>
            </div>
          ))}
        </div>
      </article>
    );
  }

  // 6. external_receipt
  if (artifact.kind === 'external_receipt') {
    const safeUrl = sanitizeExternalUrl(data.external_url);
    const verified = Boolean(data.verified_via_get);
    return (
      <article className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 space-y-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <ShieldCheck className="w-4 h-4 text-[#22C55E]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
          </div>
          <span
            className={`inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded border ${
              verified
                ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
                : 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/50'
            }`}
          >
            {verified ? <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" /> : <Activity className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{verified ? 'GET Verified' : String(data.status || 'Recorded')}</span>
          </span>
        </div>
        <p className="text-xs text-slate-300">{artifact.summary}</p>
        <div className="text-xs font-mono text-slate-300 flex flex-wrap items-center justify-between gap-2 bg-[#10151E] p-2.5 rounded-lg border border-[#2A3649]">
          <span>
            {String(data.provider || 'provider')} • {String(data.external_id || artifact.artifact_id)}
          </span>
          {safeUrl && (
            <a
              href={safeUrl}
              target="_blank"
              rel="noreferrer noopener"
              className="inline-flex items-center gap-1 text-[#818CF8] hover:text-indigo-200 underline underline-offset-2"
            >
              Open Receipt <ExternalLink className="w-3.5 h-3.5" aria-hidden="true" />
            </a>
          )}
        </div>
      </article>
    );
  }

  // 7. regression_result
  if (artifact.kind === 'regression_result') {
    const passed = Boolean(data.passed);
    return (
      <article className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FlaskConical className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
            <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
          </div>
          <span
            className={`inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded border ${
              passed
                ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
                : 'bg-rose-950/90 text-rose-200 border-[#EF4444]/50'
            }`}
          >
            {passed ? <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" /> : <XCircle className="w-3.5 h-3.5" aria-hidden="true" />}
            <span>{passed ? 'Regression Passed' : 'Regression Failed'}</span>
          </span>
        </div>
        <p className="text-xs text-slate-300">{artifact.summary}</p>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 text-xs">
          <div className="bg-[#10151E] border border-[#EF4444]/40 rounded-lg p-2.5">
            <div className="text-[11px] font-mono text-rose-300 font-semibold mb-1">Before (Defective)</div>
            <pre className="text-[11px] font-mono text-slate-200 whitespace-pre-wrap break-all">
              {JSON.stringify(data.before_outcome || {}, null, 2)}
            </pre>
          </div>
          <div className="bg-[#10151E] border border-[#22C55E]/40 rounded-lg p-2.5">
            <div className="text-[11px] font-mono text-emerald-300 font-semibold mb-1">After (Fixed)</div>
            <pre className="text-[11px] font-mono text-slate-200 whitespace-pre-wrap break-all">
              {JSON.stringify(data.after_outcome || {}, null, 2)}
            </pre>
          </div>
        </div>
      </article>
    );
  }

  // 8. timeline & safe fallback for unknown types (never raw HTML)
  return (
    <article className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2">
          <FileText className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
          <h4 className="text-sm font-semibold text-slate-100">{artifact.title}</h4>
        </div>
        <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-[#10151E] text-slate-300 border border-[#2A3649]">
          {artifact.kind}
        </span>
      </div>
      <p className="text-xs text-slate-200">{artifact.summary}</p>
      {Object.keys(data).length > 0 && (
        <pre className="p-2.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-[11px] font-mono text-slate-300 overflow-x-auto max-h-40">
          <code>{JSON.stringify(data, null, 2)}</code>
        </pre>
      )}
    </article>
  );
};
