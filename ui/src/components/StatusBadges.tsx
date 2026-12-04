import React from 'react';
import {
  AlertCircle,
  AlertTriangle,
  CheckCircle2,
  Clock,
  Info,
  Loader2,
  ShieldAlert,
  ShieldCheck,
  XCircle,
} from 'lucide-react';
import { IncidentStatus, Severity } from '../contracts';

export const SeverityBadge: React.FC<{ severity: Severity | string }> = ({ severity }) => {
  const map: Record<string, { label: string; cls: string; Icon: React.ComponentType<{ className?: string }> }> = {
    P1: {
      label: 'P1 Critical',
      cls: 'bg-rose-950/90 text-rose-200 border-[#EF4444]/60',
      Icon: AlertCircle,
    },
    P2: {
      label: 'P2 High',
      cls: 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/60',
      Icon: AlertTriangle,
    },
    P3: {
      label: 'P3 Medium',
      cls: 'bg-indigo-950/90 text-indigo-200 border-[#6366F1]/50',
      Icon: Info,
    },
    P4: {
      label: 'P4 Low',
      cls: 'bg-slate-800 text-slate-200 border-slate-600',
      Icon: Info,
    },
  };
  const cfg = map[severity] || map.P3;
  const Icon = cfg.Icon;
  return (
    <span className={`inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded border ${cfg.cls}`}>
      <Icon className="w-3.5 h-3.5 shrink-0" aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
};

export const IncidentStatusBadge: React.FC<{ status: IncidentStatus | string }> = ({ status }) => {
  const map: Record<string, { label: string; cls: string; Icon: React.ComponentType<{ className?: string }> }> = {
    DETECTED: { label: 'Detected', cls: 'bg-amber-950/80 text-amber-200 border-[#F59E0B]/50', Icon: AlertTriangle },
    INVESTIGATING: { label: 'Investigating', cls: 'bg-indigo-950/80 text-indigo-200 border-[#6366F1]/50', Icon: Loader2 },
    NEEDS_EVIDENCE: { label: 'Needs Evidence', cls: 'bg-amber-950/80 text-amber-200 border-[#F59E0B]/60', Icon: ShieldAlert },
    ROOT_CAUSE_VERIFIED: { label: 'Cause Verified', cls: 'bg-emerald-950/80 text-emerald-200 border-[#22C55E]/50', Icon: ShieldCheck },
    ACTION_PROPOSED: { label: 'Action Proposed', cls: 'bg-indigo-950/80 text-indigo-200 border-[#6366F1]/60', Icon: Info },
    AWAITING_APPROVAL: { label: 'Awaiting Approval', cls: 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/60', Icon: Clock },
    EXECUTING: { label: 'Executing', cls: 'bg-indigo-950/90 text-indigo-200 border-[#6366F1]/60', Icon: Loader2 },
    REMEDIATION_STAGED: { label: 'Fix Staged', cls: 'bg-indigo-950/90 text-indigo-200 border-[#6366F1]/60', Icon: ShieldCheck },
    VERIFYING: { label: 'Verifying', cls: 'bg-indigo-950/90 text-indigo-200 border-[#6366F1]/60', Icon: Loader2 },
    RESOLVED: { label: 'Resolved', cls: 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/60', Icon: CheckCircle2 },
    FAILED: { label: 'Failed', cls: 'bg-rose-950/90 text-rose-200 border-[#EF4444]/60', Icon: XCircle },
    REOPENED: { label: 'Reopened', cls: 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/60', Icon: AlertTriangle },
  };
  const cfg = map[status] || { label: status, cls: 'bg-slate-800 text-slate-200 border-slate-600', Icon: Info };
  const Icon = cfg.Icon;
  const spin = status === 'INVESTIGATING' || status === 'EXECUTING' || status === 'VERIFYING';
  return (
    <span className={`inline-flex items-center gap-1.5 text-[11px] font-mono font-semibold px-2 py-0.5 rounded border ${cfg.cls}`}>
      <Icon className={`w-3.5 h-3.5 shrink-0 ${spin ? 'animate-spin' : ''}`} aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
};

export const VerificationBadge: React.FC<{ level?: string | null }> = ({ level }) => {
  const norm = (level || 'abstain').toLowerCase();
  if (norm.includes('verified') || norm === 'conclude' || norm === 'cause_reproduced') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-emerald-950/90 text-emerald-200 border border-[#22C55E]/50">
        <CheckCircle2 className="w-3.5 h-3.5 text-[#22C55E]" aria-hidden="true" />
        <span>Verified</span>
      </span>
    );
  }
  if (norm.includes('qualified') || norm === 'conclude_with_caveat' || norm === 'claim_supported' || norm === 'source_validated') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-amber-950/90 text-amber-200 border border-[#F59E0B]/50">
        <AlertTriangle className="w-3.5 h-3.5 text-[#F59E0B]" aria-hidden="true" />
        <span>Qualified</span>
      </span>
    );
  }
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-rose-950/90 text-rose-200 border border-[#EF4444]/50">
      <ShieldAlert className="w-3.5 h-3.5 text-[#EF4444]" aria-hidden="true" />
      <span>Abstain</span>
    </span>
  );
};
