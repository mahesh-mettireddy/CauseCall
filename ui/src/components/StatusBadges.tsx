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
      cls: 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]',
      Icon: AlertCircle,
    },
    P2: {
      label: 'P2 High',
      cls: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
      Icon: AlertTriangle,
    },
    P3: {
      label: 'P3 Medium',
      cls: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
      Icon: Info,
    },
    P4: {
      label: 'P4 Low',
      cls: 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border-[var(--cc-border-strong)]',
      Icon: Info,
    },
  };
  const cfg = map[severity] || map.P3;
  const Icon = cfg.Icon;
  return (
    <span className={`inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md border ${cfg.cls}`}>
      <Icon className="w-3 h-3 shrink-0" aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
};

export const IncidentStatusBadge: React.FC<{ status: IncidentStatus | string }> = ({ status }) => {
  const map: Record<string, { label: string; cls: string; Icon: React.ComponentType<{ className?: string }> }> = {
    DETECTED: {
      label: 'Detected',
      cls: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
      Icon: AlertTriangle,
    },
    INVESTIGATING: {
      label: 'Investigating',
      cls: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
      Icon: Loader2,
    },
    NEEDS_EVIDENCE: {
      label: 'Needs Evidence',
      cls: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
      Icon: ShieldAlert,
    },
    ROOT_CAUSE_VERIFIED: {
      label: 'Cause Verified',
      cls: 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]',
      Icon: ShieldCheck,
    },
    ACTION_PROPOSED: {
      label: 'Action Proposed',
      cls: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
      Icon: Info,
    },
    AWAITING_APPROVAL: {
      label: 'Awaiting Approval',
      cls: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
      Icon: Clock,
    },
    EXECUTING: {
      label: 'Executing',
      cls: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
      Icon: Loader2,
    },
    REMEDIATION_STAGED: {
      label: 'Fix Staged',
      cls: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
      Icon: ShieldCheck,
    },
    VERIFYING: {
      label: 'Verifying',
      cls: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
      Icon: Loader2,
    },
    RESOLVED: {
      label: 'Resolved',
      cls: 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]',
      Icon: CheckCircle2,
    },
    FAILED: {
      label: 'Failed',
      cls: 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]',
      Icon: XCircle,
    },
    REOPENED: {
      label: 'Reopened',
      cls: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
      Icon: AlertTriangle,
    },
  };
  const cfg = map[status] || {
    label: status,
    cls: 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border-[var(--cc-border-strong)]',
    Icon: Info,
  };
  const Icon = cfg.Icon;
  const spin = status === 'INVESTIGATING' || status === 'EXECUTING' || status === 'VERIFYING';
  return (
    <span className={`inline-flex items-center gap-1.5 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md border ${cfg.cls}`}>
      <Icon className={`w-3 h-3 shrink-0 ${spin ? 'animate-spin' : ''}`} aria-hidden="true" />
      <span>{cfg.label}</span>
    </span>
  );
};

export const VerificationBadge: React.FC<{ level?: string | null }> = ({ level }) => {
  const norm = (level || 'unverified').toLowerCase();
  if (
    !norm.includes('unverified') &&
    (norm.includes('verified') || norm === 'conclude' || norm === 'cause_reproduced')
  ) {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border border-[var(--cc-success-border)]">
        <CheckCircle2 className="w-3 h-3 shrink-0" aria-hidden="true" />
        <span>Verified</span>
      </span>
    );
  }
  if (norm.includes('qualified') || norm === 'conclude_with_caveat' || norm === 'claim_supported' || norm === 'source_validated') {
    return (
      <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border border-[var(--cc-warning-border)]">
        <AlertTriangle className="w-3 h-3 shrink-0" aria-hidden="true" />
        <span>Qualified</span>
      </span>
    );
  }
  const fallbackLabel = norm.includes('unverified') || norm === 'pending' ? 'Unverified' : 'Abstain';
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded-md bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border border-[var(--cc-danger-border)]">
      <ShieldAlert className="w-3 h-3 shrink-0" aria-hidden="true" />
      <span>{fallbackLabel}</span>
    </span>
  );
};
