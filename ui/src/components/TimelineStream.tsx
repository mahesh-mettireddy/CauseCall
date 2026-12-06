import React, { useRef, useEffect, useState, useMemo } from 'react';
import { SSEEvent, Contradiction } from '../types';
import {
  Activity,
  ShieldCheck,
  Zap,
  Search,
  CheckCircle2,
  XCircle,
  AlertTriangle,
  FileText,
  Layers,
  Clock,
  Filter,
} from 'lucide-react';

interface TimelineStreamProps {
  events: SSEEvent[];
  contradictions?: Contradiction[];
  isStreaming?: boolean;
}

const MILESTONE_TYPES = new Set([
  'turn_started',
  'turn_paused',
  'turn_resumed',
  'turn_cancelled',
  'route_selected',
  'specialist_started',
  'independent_verification',
  'investigation_redirected',
  'masking_done',
  'ticket_masked',
  'plan_created',
  'routing_decided',
  'verifier_result',
  'evidence_verified',
  'contradiction_found',
  'contradiction_detected',
  'hypothesis_update',
  'hypotheses_ranked',
  'trust_update',
  'trust_evaluated',
  'abstain',
  'report_ready',
  'proposal_ready',
  'policy_halted',
  'awaiting_approval',
  'decision_recorded',
  'decision',
  'action_executing',
  'effect_verified',
  'regression_completed',
  'incident_resolved',
  'write_back_done',
]);

export const TimelineStream: React.FC<TimelineStreamProps> = ({
  events,
  contradictions = [],
  isStreaming = false,
}) => {
  const containerRef = useRef<HTMLDivElement>(null);
  const [filterMode, setFilterMode] = useState<'all' | 'milestones' | 'alerts'>('all');

  const sortedEvents = useMemo(() => {
    return [...events].sort((a, b) => (a.seq || 0) - (b.seq || 0));
  }, [events]);

  const filteredEvents = useMemo(() => {
    if (filterMode === 'milestones') {
      return sortedEvents.filter((e) => MILESTONE_TYPES.has(e.type));
    }
    if (filterMode === 'alerts') {
      return sortedEvents.filter((e) =>
        [
          'contradiction_found',
          'contradiction_detected',
          'evidence_dropped',
          'evidence_rejected',
          'tool_budget_rejected',
          'tool_failed',
          'abstain',
          'policy_halted',
          'writeback_blocked',
          'error',
        ].includes(e.type) ||
        (e.type === 'masking_done' && e.data?.injection_detected) ||
        (e.type === 'verifier_result' && (e.data?.dropped_count ?? 0) > 0)
      );
    }
    return sortedEvents;
  }, [sortedEvents, filterMode]);

  useEffect(() => {
    if (containerRef.current && isStreaming) {
      containerRef.current.scrollTop = containerRef.current.scrollHeight;
    }
  }, [filteredEvents.length, isStreaming]);

  const getEventMeta = (type: string) => {
    switch (type) {
      case 'turn_started':
        return { stage: 'TURN', label: 'Investigation Turn Started', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Activity };
      case 'turn_paused':
        return { stage: 'STEER', label: 'Investigation Paused', color: 'text-[var(--cc-warning-fg)]', bg: 'bg-[var(--cc-warning-soft)] border-[var(--cc-warning-border)]', icon: Clock };
      case 'turn_resumed':
        return { stage: 'STEER', label: 'Investigation Resumed', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: Activity };
      case 'turn_cancelled':
        return { stage: 'STEER', label: 'Investigation Stopped', color: 'text-[var(--cc-danger-fg)]', bg: 'bg-[var(--cc-danger-soft)] border-[var(--cc-danger-border)]', icon: XCircle };
      case 'investigation_redirected':
        return { stage: 'STEER', label: 'Operator Steered Investigation', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Zap };
      case 'route_selected':
      case 'routing_decided':
      case 'plan_created':
        return { stage: 'ROUTE', label: 'Adaptive Route Selected', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Zap };
      case 'specialist_started':
      case 'adk_orchestration':
        return { stage: 'INVESTIGATE', label: 'Specialist Dispatched', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)]', icon: Activity };
      case 'independent_verification':
        return { stage: 'VERIFY', label: 'Independent Verification', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: ShieldCheck };
      case 'ticket_masked':
      case 'masking_done':
        return { stage: 'GUARD', label: 'PII Redaction & Injection Guard', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)]', icon: ShieldCheck };
      case 'leak_check_passed':
        return { stage: 'GUARD', label: 'Output Sanitizer Passed', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: ShieldCheck };
      case 'agent_skipped':
        return { stage: 'ROUTE', label: 'Specialist Pruned', color: 'text-[var(--cc-text-muted)]', bg: 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)]', icon: Zap };
      case 'specialist_spawned':
      case 'tool_started':
        return { stage: 'TOOL', label: 'Read-Only Tool Started', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)]', icon: Activity };
      case 'specialist_evidence':
      case 'card_added':
        return { stage: 'EVIDENCE', label: 'Evidentiary Pointer Collected', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Search };
      case 'tool_completed':
      case 'tool_finished':
        return { stage: 'TOOL', label: 'Tool Completed', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)]', icon: CheckCircle2 };
      case 'tool_failed':
        return { stage: 'TOOL', label: 'Tool Failed', color: 'text-[var(--cc-danger-fg)]', bg: 'bg-[var(--cc-danger-soft)] border-[var(--cc-danger-border)]', icon: XCircle };
      case 'evidence_verified':
      case 'verifier_result':
        return { stage: 'VERIFY', label: 'Evidence Verified', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: CheckCircle2 };
      case 'evidence_rejected':
      case 'evidence_dropped':
      case 'tool_budget_rejected':
        return { stage: 'VERIFY', label: 'Unverified Claim Dropped', color: 'text-[var(--cc-danger-fg)]', bg: 'bg-[var(--cc-danger-soft)] border-[var(--cc-danger-border)]', icon: XCircle };
      case 'contradiction_detected':
      case 'contradiction_found':
        return { stage: 'RECONCILE', label: 'Contradiction Flagged', color: 'text-[var(--cc-warning-fg)]', bg: 'bg-[var(--cc-warning-soft)] border-[var(--cc-warning-border)]', icon: AlertTriangle };
      case 'hypotheses_ranked':
      case 'hypothesis_update':
        return { stage: 'ANALYZE', label: 'Hypotheses Ranked', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Layers };
      case 'trust_evaluated':
      case 'trust_update':
        return { stage: 'TRUST', label: 'Trust Gate Computed', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Activity };
      case 'abstain':
        return { stage: 'ABSTAIN', label: 'Principled Abstention', color: 'text-[var(--cc-warning-fg)]', bg: 'bg-[var(--cc-warning-soft)] border-[var(--cc-warning-border)]', icon: AlertTriangle };
      case 'report_ready':
        return { stage: 'REPORT', label: 'Verified Report Ready', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: FileText };
      case 'proposal_ready':
        return { stage: 'APPROVAL', label: 'Action Proposal Drafted', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: ShieldCheck };
      case 'policy_halted':
      case 'writeback_blocked':
        return { stage: 'POLICY', label: 'Policy Gate Halted Action', color: 'text-[var(--cc-danger-fg)]', bg: 'bg-[var(--cc-danger-soft)] border-[var(--cc-danger-border)]', icon: ShieldCheck };
      case 'awaiting_approval':
      case 'awaiting_human':
        return { stage: 'APPROVAL', label: 'Awaiting On-Screen Approval', color: 'text-[var(--cc-warning-fg)]', bg: 'bg-[var(--cc-warning-soft)] border-[var(--cc-warning-border)]', icon: Clock };
      case 'decision_recorded':
      case 'decision':
        return { stage: 'APPROVAL', label: 'Operator Decision Recorded', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: ShieldCheck };
      case 'action_executing':
      case 'operation_reserved':
        return { stage: 'EXECUTE', label: 'Action Executing', color: 'text-[var(--cc-accent-fg)]', bg: 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)]', icon: Activity };
      case 'effect_verified':
      case 'regression_completed':
      case 'incident_resolved':
      case 'write_back_done':
        return { stage: 'VERIFIED', label: 'Effect & Regression Verified', color: 'text-[var(--cc-success-fg)]', bg: 'bg-[var(--cc-success-soft)] border-[var(--cc-success-border)]', icon: CheckCircle2 };
      default:
        return { stage: 'EVENT', label: type, color: 'text-[var(--cc-text-secondary)]', bg: 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)]', icon: Activity };
    }
  };

  const renderEventDetail = (e: SSEEvent) => {
    const d = e.data || {};
    if (e.type === 'route_selected') {
      const specs = Array.isArray(d.specialists) ? d.specialists.join(', ') : 'none';
      const meas = typeof d.latency_ms === 'number' ? ` (${d.latency_ms}ms)` : '';
      return `Route: ${d.route || 'routine'} • Model: ${d.model || 'n/a'} • Specialists: [${specs}]${meas}`;
    }
    if (e.type === 'independent_verification') {
      const meas = typeof d.latency_ms === 'number' ? ` • ${d.latency_ms}ms` : '';
      return `Status: ${d.status || 'completed'}${d.agreed !== undefined ? ` • Agreed: ${String(d.agreed)}` : ''}${meas}`;
    }
    if (e.type === 'investigation_redirected') {
      return d.message || d.reason || 'Operator redirected investigation focus.';
    }
    if (e.type === 'masking_done' || e.type === 'ticket_masked') {
      const count = d.pii_redacted_count ?? 0;
      const types = Array.isArray(d.redacted_types) && d.redacted_types.length > 0 ? ` [${d.redacted_types.join(', ')}]` : '';
      const inj = d.injection_detected ? ` • Prompt Injection Quarantined` : ' • Clean payload verified';
      return `Scrubbed ${count} sensitive PII token(s)${types}${inj}`;
    }
    if (e.type === 'plan_created' || e.type === 'routing_decided') {
      const active = Array.isArray(d.active_agents) ? d.active_agents.join(', ') : '';
      const skippedCount = d.skipped_agents ? Object.keys(d.skipped_agents).length : 0;
      return `Classified as ${d.ticket_class} (${d.severity}) • Dispatched [${active}] • Pruned ${skippedCount} unneeded agent(s)`;
    }
    if (e.type === 'agent_skipped') {
      return `${d.agent}: ${d.reason || 'Pruned by dynamic router'}`;
    }
    if (e.type === 'tool_started') {
      return `${d.agent || d.specialist || 'Tool'} → ${d.tool || d.tool_name || 'read'}()`;
    }
    if (e.type === 'card_added') {
      return `${d.agent} → extracted evidence pointer ${d.card_id}`;
    }
    if (e.type === 'tool_completed' || e.type === 'tool_finished') {
      const lat = typeof d.latency_ms === 'number' ? ` in ${d.latency_ms}ms` : '';
      return `${d.agent || d.tool_name || 'Tool'} completed${lat}${d.summary ? `: ${d.summary}` : ''}`;
    }
    if (e.type === 'verifier_result') {
      return `Verified ${d.verified_count ?? 0} grounded pointer(s) against source AST/logs • Dropped ${d.dropped_count ?? 0} unverified claim(s)`;
    }
    if (e.type === 'contradiction_found' || e.type === 'contradiction_detected') {
      return `[${d.kind}] ${d.note || ''}`;
    }
    if (e.type === 'hypothesis_update' || e.type === 'hypotheses_ranked') {
      const top = Array.isArray(d.hypotheses) && d.hypotheses[0];
      return top
        ? `Primary Hypothesis (${Math.round((top.score || 0) * 100)}% confidence): ${top.statement}`
        : 'Fast-path resolution or principled abstention (no speculative code hypothesis required)';
    }
    if (e.type === 'trust_update' || e.type === 'trust_evaluated') {
      return `Trust Score = ${Number(d.score || 0).toFixed(2)} (${d.band} Band) → Enforced Policy: ${d.policy_action}`;
    }
    if (e.type === 'abstain') {
      return d.rationale || 'Abstaining until client provides clarifying diagnostic details';
    }
    if (e.type === 'policy_halted') {
      return `${d.policy_action}: ${d.reason || 'Automated write-back halted by policy gate'}`;
    }
    if (e.type === 'report_ready') {
      return `Investigation ${d.investigation_id} cryptographically bound (SHA-256: ${(d.report_hash || '').slice(0, 16)}...)`;
    }
    if (e.type === 'write_back_done') {
      return `Idempotent write-back committed: ${JSON.stringify(d)}`;
    }
    if (d.specialist && d.claim) {
      return `[${d.specialist}] "${d.claim}"`;
    }
    return d.message || d.reason || d.claim || (d.status ? `Status: ${d.status}` : `Event ${e.type}`);
  };

  return (
    <div className="bg-[var(--cc-surface)] border border-[var(--cc-border)] rounded-xl p-3.5 flex flex-col">
      {/* Header with Filter Pills */}
      <div className="flex flex-wrap items-center justify-between gap-2 pb-3 mb-3 border-b border-[var(--cc-border)] shrink-0">
        <div className="flex items-center gap-2">
          <Activity className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
          <h3 className="font-semibold text-xs uppercase tracking-wider text-[var(--cc-text)]">
            Execution Trace Stream
          </h3>
          <span className="font-mono text-[10px] px-2 py-0.5 rounded bg-[var(--cc-surface-alt)] text-[var(--cc-accent-fg)] border border-[var(--cc-border)]">
            {filteredEvents.length} / {sortedEvents.length}
          </span>
          {isStreaming && (
            <span className="flex items-center gap-1.5 text-[10px] text-[var(--cc-success-fg)] font-mono bg-[var(--cc-success-soft)] px-2 py-0.5 rounded border border-[var(--cc-success-border)]">
              <span className="w-1.5 h-1.5 rounded-full bg-[var(--cc-success)] inline-block" aria-hidden="true" />
              LIVE SSE
            </span>
          )}
        </div>

        {/* Stream Filter Controls */}
        <div className="flex items-center gap-1 bg-[var(--cc-surface-alt)] p-0.5 rounded-lg border border-[var(--cc-border)] text-[10px] font-medium">
          <Filter className="w-3 h-3 text-[var(--cc-text-muted)] ml-1.5 mr-0.5" aria-hidden="true" />
          <button
            type="button"
            aria-pressed={filterMode === 'all'}
            onClick={() => setFilterMode('all')}
            className={`min-h-[28px] px-2.5 py-1 rounded transition-colors ${
              filterMode === 'all' ? 'bg-[var(--cc-accent)] text-white font-semibold' : 'text-[var(--cc-text-muted)] hover:text-[var(--cc-text)]'
            }`}
          >
            All ({sortedEvents.length})
          </button>
          <button
            type="button"
            aria-pressed={filterMode === 'milestones'}
            onClick={() => setFilterMode('milestones')}
            className={`min-h-[28px] px-2.5 py-1 rounded transition-colors ${
              filterMode === 'milestones' ? 'bg-[var(--cc-accent)] text-white font-semibold' : 'text-[var(--cc-text-muted)] hover:text-[var(--cc-text)]'
            }`}
          >
            Key Stages
          </button>
          <button
            type="button"
            aria-pressed={filterMode === 'alerts'}
            onClick={() => setFilterMode('alerts')}
            className={`min-h-[28px] px-2.5 py-1 rounded transition-colors ${
              filterMode === 'alerts' ? 'bg-[var(--cc-warning)] text-slate-950 font-semibold' : 'text-[var(--cc-text-muted)] hover:text-[var(--cc-text)]'
            }`}
          >
            Alerts
          </button>
        </div>
      </div>

      {/* Contradictions Alert Box */}
      {contradictions.length > 0 && (
        <div className="mb-3 p-3 rounded-xl bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] shrink-0 space-y-2">
          <div className="flex items-center justify-between">
            <div className="flex items-center gap-2 text-xs font-semibold text-[var(--cc-warning-fg)]">
              <AlertTriangle className="w-4 h-4" aria-hidden="true" />
              <span>Contradictions Flagged ({contradictions.length})</span>
            </div>
          </div>
          <div className="grid grid-cols-1 gap-2">
            {contradictions.map((c, i) => (
              <div key={i} className="text-xs bg-[var(--cc-surface)] p-2.5 rounded-lg border border-[var(--cc-warning-border)] text-[var(--cc-text)] space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[10px] font-bold px-2 py-0.5 rounded bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)]">
                    {c.kind}
                  </span>
                  <span className="text-[10px] font-mono text-[var(--cc-text-muted)]">
                    {c.deterministic ? 'Deterministic Check' : 'Semantic Check'}
                  </span>
                </div>
                <p className="text-[11px] leading-relaxed text-[var(--cc-text-secondary)]">{c.note}</p>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* Events Log */}
      <div ref={containerRef} className="space-y-2 pr-1">
        {filteredEvents.length === 0 ? (
          <div className="text-center py-8 text-[var(--cc-text-muted)] text-xs bg-[var(--cc-surface-alt)] rounded-lg border border-[var(--cc-border)]">
            {sortedEvents.length === 0
              ? 'Start an investigation in the Workspace to view real-time execution events.'
              : 'No events match the active filter.'}
          </div>
        ) : (
          filteredEvents.map((e, idx) => {
            const meta = getEventMeta(e.type);
            const Icon = meta.icon;

            return (
              <div
                key={`${e.seq ?? idx}-${e.type}-${idx}`}
                className={`p-2.5 rounded-lg border text-xs ${meta.bg}`}
              >
                <div className="flex items-center justify-between gap-2 mb-1">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="font-mono text-[10px] font-bold px-1.5 py-0.5 rounded bg-[var(--cc-surface)] text-[var(--cc-text-muted)] border border-[var(--cc-border)]">
                      #{String(e.seq).padStart(2, '0')}
                    </span>
                    <span className="font-mono text-[9px] font-bold px-1.5 py-0.5 rounded bg-[var(--cc-surface)] text-[var(--cc-accent-fg)] border border-[var(--cc-border)]">
                      {meta.stage}
                    </span>
                    <Icon className={`w-3.5 h-3.5 ${meta.color} shrink-0`} aria-hidden="true" />
                    <span className={`font-semibold text-xs ${meta.color}`}>
                      {meta.label}
                    </span>
                  </div>
                  <span className="text-[10px] font-mono text-[var(--cc-text-muted)] shrink-0">
                    {e.ts ? new Date(e.ts).toLocaleTimeString() : `seq:${e.seq}`}
                  </span>
                </div>

                <div className="text-[11px] text-[var(--cc-text-secondary)] font-mono leading-relaxed pl-2 border-l-2 border-[var(--cc-border-strong)] ml-1 mt-1.5 break-words">
                  {renderEventDetail(e)}
                </div>
              </div>
            );
          })
        )}
      </div>
    </div>
  );
};
