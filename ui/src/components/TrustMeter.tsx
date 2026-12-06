import React, { useState } from 'react';
import { TrustSummary } from '../types';
import { Shield, ShieldAlert, ShieldCheck, Info, ChevronDown, ChevronUp } from 'lucide-react';

interface TrustMeterProps {
  trust?: TrustSummary;
}

export const TrustMeter: React.FC<TrustMeterProps> = ({ trust }) => {
  const [showBreakdown, setShowBreakdown] = useState(false);

  if (!trust) {
    return (
      <div className="bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] rounded-xl p-4 text-center text-[var(--cc-text-muted)] text-xs">
        No trust assessment available yet
      </div>
    );
  }

  const scorePct = Math.round(trust.score * 100);

  const bandConfig = {
    HIGH: {
      color: 'text-[var(--cc-success-fg)]',
      bg: 'bg-[var(--cc-success-soft)]',
      border: 'border-[var(--cc-success-border)]',
      bar: 'bg-[var(--cc-success)]',
      icon: ShieldCheck,
      desc: 'High confidence. Deterministically grounded across multi-source evidence.',
    },
    MEDIUM: {
      color: 'text-[var(--cc-warning-fg)]',
      bg: 'bg-[var(--cc-warning-soft)]',
      border: 'border-[var(--cc-warning-border)]',
      bar: 'bg-[var(--cc-warning)]',
      icon: Shield,
      desc: 'Medium confidence. Single specialist or minor contradiction detected.',
    },
    LOW: {
      color: 'text-[var(--cc-danger-fg)]',
      bg: 'bg-[var(--cc-danger-soft)]',
      border: 'border-[var(--cc-danger-border)]',
      bar: 'bg-[var(--cc-danger)]',
      icon: ShieldAlert,
      desc: 'Low confidence / Abstention policy triggered. Manual engineering triage required.',
    },
  }[trust.band] || {
    color: 'text-[var(--cc-text-secondary)]',
    bg: 'bg-[var(--cc-surface-alt)]',
    border: 'border-[var(--cc-border)]',
    bar: 'bg-[var(--cc-text-muted)]',
    icon: Shield,
    desc: 'Unclassified',
  };

  const Icon = bandConfig.icon;

  const policyActionBadges: Record<string, { label: string; class: string }> = {
    CONCLUDE: { label: 'POLICY: CONCLUDE', class: 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]' },
    CONCLUDE_WITH_CAVEAT: { label: 'POLICY: CONCLUDE WITH CAVEAT', class: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]' },
    ABSTAIN: { label: 'POLICY: ABSTAIN', class: 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]' },
    ESCALATE_SECURITY: { label: 'POLICY: ESCALATE SECURITY', class: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]' },
  };

  const gateOutcomeBadges: Record<string, { label: string; class: string }> = {
    REPRODUCED_IN_FIXTURE: {
      label: 'GATE: REPRODUCED',
      class: 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]',
    },
    SUPPORTED_HYPOTHESIS: {
      label: 'GATE: SUPPORTED',
      class: 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]',
    },
    NEED_EVIDENCE: {
      label: 'GATE: NEED EVIDENCE',
      class: 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]',
    },
    BLOCKED: {
      label: 'GATE: BLOCKED',
      class: 'bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)] border-[var(--cc-danger-border)]',
    },
  };

  const currentPolicy = policyActionBadges[trust.policy_action] || {
    label: `POLICY: ${trust.policy_action}`,
    class: 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border-[var(--cc-border)]',
  };
  const currentGate = trust.gate_outcome ? gateOutcomeBadges[trust.gate_outcome] : undefined;

  const comps = trust.components || {
    c_ver: 0,
    c_div: 0,
    c_spec: 0,
    c_time: 0,
    p_contra: 0,
    p_unver: 0,
    unique_provenance_count: 0,
  };

  return (
    <div className={`rounded-xl border ${bandConfig.border} ${bandConfig.bg} p-4`}>
      <div className="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div className="flex items-center gap-2">
          <Icon className={`w-4 h-4 ${bandConfig.color}`} aria-hidden="true" />
          <span className="font-semibold text-sm text-[var(--cc-text)]">Evidentiary Trust Gate</span>
          <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded border ${bandConfig.border} ${bandConfig.color} bg-[var(--cc-surface)]`}>
            {trust.band}
          </span>
        </div>

        <div className="flex items-center gap-1.5 flex-wrap">
          {currentGate && (
            <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded border ${currentGate.class}`}>
              {currentGate.label}
            </span>
          )}
          <span className={`text-[10px] font-mono font-bold px-2 py-0.5 rounded border ${currentPolicy.class}`}>
            {currentPolicy.label}
          </span>
          <span className={`text-xl font-mono font-bold ${bandConfig.color}`}>
            {(typeof trust.score === 'number' && Number.isFinite(trust.score) ? trust.score : 0).toFixed(2)}
          </span>
        </div>
      </div>

      <div
        role="progressbar"
        aria-label="Trust confidence score"
        aria-valuemin={0}
        aria-valuemax={100}
        aria-valuenow={Math.round(scorePct)}
        className="w-full h-2 bg-[var(--cc-surface)] rounded-full overflow-hidden border border-[var(--cc-border)] my-2"
      >
        <div
          className={`h-full ${bandConfig.bar} transition-all duration-500`}
          style={{ width: `${scorePct <= 0 ? 0 : Math.min(100, Math.max(4, scorePct))}%` }}
        />
      </div>

      <p className="text-xs text-[var(--cc-text-secondary)] mt-2 leading-relaxed">
        {trust.rationale || bandConfig.desc}
      </p>

      {trust.gate_reasons && trust.gate_reasons.length > 0 && (
        <div className="mt-2 pt-2 border-t border-[var(--cc-border)] text-[11px] font-mono text-[var(--cc-text-secondary)] space-y-0.5">
          {trust.gate_reasons.map((reason, idx) => (
            <div key={idx} className="flex items-start gap-1.5">
              <span className="text-[var(--cc-accent-fg)]">▸</span>
              <span>{reason}</span>
            </div>
          ))}
        </div>
      )}

      <div className="mt-3 pt-2 border-t border-[var(--cc-border)]">
        <button
          type="button"
          aria-expanded={showBreakdown}
          onClick={() => setShowBreakdown(!showBreakdown)}
          className="min-h-[36px] flex items-center justify-between w-full text-[11px] font-medium text-[var(--cc-text-muted)] hover:text-[var(--cc-text)] transition-colors"
        >
          <span className="flex items-center gap-1.5">
            <Info className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            <span>Inspect Trust Formula Breakdown</span>
          </span>
          {showBreakdown ? <ChevronUp className="w-3.5 h-3.5" aria-hidden="true" /> : <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />}
        </button>

        {showBreakdown && (
          <div className="mt-3 grid grid-cols-2 sm:grid-cols-3 gap-2 text-xs font-mono bg-[var(--cc-surface)] p-3 rounded-lg border border-[var(--cc-border)]">
            {[
              { name: 'c_ver (0.40)', val: `+${(0.40 * comps.c_ver).toFixed(2)}`, sub: `${comps.unique_provenance_count ?? 0} unique`, pos: true },
              { name: 'c_div (0.25)', val: `+${(0.25 * comps.c_div).toFixed(2)}`, sub: 'Diversity', pos: true },
              { name: 'c_spec (0.20)', val: `+${(0.20 * comps.c_spec).toFixed(2)}`, sub: 'Specialists', pos: true },
              { name: 'c_time (0.15)', val: `+${(0.15 * comps.c_time).toFixed(2)}`, sub: 'Time sync', pos: true },
              { name: 'p_contra (-0.30)', val: `-${(0.30 * comps.p_contra).toFixed(2)}`, sub: 'Conflicts', pos: false },
              { name: 'p_unver (-0.20)', val: `-${(0.20 * comps.p_unver).toFixed(2)}`, sub: 'Drops', pos: false },
            ].map((item) => (
              <div key={item.name} className="p-2 rounded bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                <div className="text-[10px] text-[var(--cc-text-muted)]">{item.name}</div>
                <div className={`font-bold mt-0.5 ${item.pos ? 'text-[var(--cc-success-fg)]' : 'text-[var(--cc-danger-fg)]'}`}>
                  {item.val}
                </div>
                <div className="text-[9px] text-[var(--cc-text-muted)]">{item.sub}</div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
};
