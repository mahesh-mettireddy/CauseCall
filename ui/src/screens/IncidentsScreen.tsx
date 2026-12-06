import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { DemoSessionInfo, IncidentRecord, IncidentStatus, Severity } from '../contracts';
import { listIncidents } from '../api';
import { IncidentStatusBadge, SeverityBadge } from '../components/StatusBadges';
import {
  AlertTriangle,
  ArrowRight,
  Clock,
  FlaskConical,
  GitCommit,
  RefreshCw,
  Search,
} from 'lucide-react';

interface IncidentsScreenProps {
  session: DemoSessionInfo | null;
  sharedIncidents?: IncidentRecord[];
  sharedLoading?: boolean;
  onRefreshIncidents?: () => Promise<void> | void;
  onOpenIncident: (incidentId: string) => void;
  onNavigateSandbox: () => void;
}

const ALL_STATUSES: Array<'ALL' | IncidentStatus> = [
  'ALL',
  'DETECTED',
  'INVESTIGATING',
  'NEEDS_EVIDENCE',
  'ROOT_CAUSE_VERIFIED',
  'ACTION_PROPOSED',
  'AWAITING_APPROVAL',
  'EXECUTING',
  'REMEDIATION_STAGED',
  'VERIFYING',
  'RESOLVED',
  'FAILED',
  'REOPENED',
];

const ALL_SEVERITIES: Array<'ALL' | Severity> = ['ALL', 'P1', 'P2', 'P3', 'P4'];

export const IncidentsScreen: React.FC<IncidentsScreenProps> = ({
  session,
  sharedIncidents,
  sharedLoading,
  onRefreshIncidents,
  onOpenIncident,
  onNavigateSandbox,
}) => {
  const [localIncidents, setLocalIncidents] = useState<IncidentRecord[]>([]);
  const [localLoading, setLocalLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<'ALL' | IncidentStatus>('ALL');
  const [severityFilter, setSeverityFilter] = useState<'ALL' | Severity>('ALL');
  const [ownerFilter, setOwnerFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');

  const incidents = sharedIncidents ?? localIncidents;
  const loading = sharedLoading ?? localLoading;

  const fetchIncidents = useCallback(async () => {
    setError(null);
    if (onRefreshIncidents) {
      try {
        await onRefreshIncidents();
      } catch (err) {
        setError(err instanceof Error ? err.message : 'Unable to load scoped incidents');
      }
      return;
    }
    setLocalLoading(true);
    try {
      const rows = await listIncidents({
        status: statusFilter,
        severity: severityFilter,
        limit: 100,
      });
      setLocalIncidents(rows);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load scoped incidents');
    } finally {
      setLocalLoading(false);
    }
  }, [onRefreshIncidents, statusFilter, severityFilter]);

  useEffect(() => {
    if (session?.session_id && !sharedIncidents) {
      fetchIncidents();
    }
  }, [fetchIncidents, session?.session_id, sharedIncidents]);

  const filtered = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    const own = ownerFilter.trim().toLowerCase();
    return incidents.filter((inc) => {
      if (statusFilter !== 'ALL' && inc.status !== statusFilter) return false;
      if (severityFilter !== 'ALL' && inc.severity !== severityFilter) return false;
      if (own) {
        const team = (inc.owner_team || '').toLowerCase();
        const assignee = (inc.owner_assignee || '').toLowerCase();
        if (!team.includes(own) && !assignee.includes(own)) return false;
      }
      if (q) {
        const hay = [
          inc.incident_id,
          inc.title,
          inc.description,
          inc.trace_id,
          inc.signature,
          inc.bad_sha,
          ...(inc.culprit_files || []),
        ]
          .join(' ')
          .toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [incidents, statusFilter, severityFilter, ownerFilter, searchQuery]);

  return (
    <div className="max-w-5xl mx-auto w-full p-4 sm:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-semibold tracking-tight text-[var(--cc-text)]">
            Session Incidents
          </h1>
          <p className="text-xs sm:text-sm text-[var(--cc-text-muted)] mt-0.5">
            Tenant-scoped incidents persisted in transactional storage. New failures always require fresh verification.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={loading}
            onClick={fetchIncidents}
            className="min-h-[42px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-alt)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium disabled:opacity-50"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            onClick={onNavigateSandbox}
            className="min-h-[42px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold"
          >
            <FlaskConical className="w-4 h-4" aria-hidden="true" />
            <span>Open Sandbox</span>
          </button>
        </div>
      </div>

      {/* Filters */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 bg-[var(--cc-surface)] p-4 rounded-2xl border border-[var(--cc-border)] shadow-[var(--cc-shadow-sm)]">
        <div>
          <label htmlFor="inc-search" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
            Search ID / Trace / SHA
          </label>
          <div className="relative">
            <Search className="w-4 h-4 text-[var(--cc-text-muted)] absolute left-3 top-3" aria-hidden="true" />
            <input
              id="inc-search"
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter incidents…"
              className="w-full min-h-[40px] pl-9 pr-3 py-1.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
            />
          </div>
        </div>

        <div>
          <label htmlFor="inc-status" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
            Status
          </label>
          <select
            id="inc-status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as 'ALL' | IncidentStatus)}
            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
          >
            {ALL_STATUSES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="inc-severity" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
            Severity
          </label>
          <select
            id="inc-severity"
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value as 'ALL' | Severity)}
            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
          >
            {ALL_SEVERITIES.map((sv) => (
              <option key={sv} value={sv}>
                {sv}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="inc-owner" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
            Owner Team / Assignee
          </label>
          <input
            id="inc-owner"
            type="text"
            value={ownerFilter}
            onChange={(e) => setOwnerFilter(e.target.value)}
            placeholder="e.g. team-payments"
            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
          />
        </div>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-xl bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)] flex items-center justify-between gap-3">
          <span>{error}</span>
          <button
            type="button"
            disabled={loading}
            onClick={fetchIncidents}
            className="shrink-0 px-2.5 py-1 rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-danger-border)] text-[var(--cc-danger-fg)] font-semibold hover:opacity-90 disabled:opacity-50"
          >
            Retry
          </button>
        </div>
      )}

      {loading && filtered.length === 0 ? (
        <div className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-8 text-center space-y-2 shadow-[var(--cc-shadow-sm)]">
          <RefreshCw className="w-5 h-5 animate-spin text-[var(--cc-accent-fg)] mx-auto" aria-hidden="true" />
          <p className="text-xs sm:text-sm text-[var(--cc-text-muted)]">Loading tenant incidents…</p>
        </div>
      ) : filtered.length === 0 ? (
        <div className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-8 text-center space-y-3 shadow-[var(--cc-shadow-sm)]">
          <h2 className="text-base font-semibold text-[var(--cc-text)]">
            {incidents.length === 0 ? 'No incidents recorded in this session' : 'No incidents match active filters'}
          </h2>
          <p className="text-xs sm:text-sm text-[var(--cc-text-muted)] max-w-lg mx-auto">
            {incidents.length === 0
              ? 'Trigger a synthetic transfer in the Sandbox or ask CauseCall in the Workspace to create a real trace-linked incident.'
              : 'Adjust or clear your active status, severity, owner, or search filters to view recorded incidents.'}
          </p>
          <div className="pt-2 flex flex-wrap items-center justify-center gap-2">
            {incidents.length > 0 && (
              <button
                type="button"
                onClick={() => {
                  setStatusFilter('ALL');
                  setSeverityFilter('ALL');
                  setOwnerFilter('');
                  setSearchQuery('');
                }}
                className="min-h-[44px] inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] text-sm font-medium"
              >
                Clear Filters
              </button>
            )}
            <button
              type="button"
              onClick={onNavigateSandbox}
              className="min-h-[44px] inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-sm font-semibold"
            >
              <FlaskConical className="w-4 h-4" aria-hidden="true" />
              <span>Go to Sandbox</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          {filtered.map((inc) => {
            const isResolved = inc.status === 'RESOLVED';
            const hasVerifiedRootCause = !isResolved && Boolean(inc.verified_report_ref);
            return (
              <article
                key={inc.incident_id}
                className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4 shadow-[var(--cc-shadow-sm)]"
              >
                <div className="space-y-2 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-bold text-[var(--cc-accent-fg)]">{inc.incident_id}</span>
                    <IncidentStatusBadge status={inc.status} />
                    <SeverityBadge severity={inc.severity} />
                    {isResolved && inc.verified_report_ref && (
                      <span className="inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded-md bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border border-[var(--cc-success-border)]">
                        <AlertTriangle className="w-3 h-3" aria-hidden="true" />
                        <span>Verified Resolution Recorded</span>
                      </span>
                    )}
                    {hasVerifiedRootCause && (
                      <span className="inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded-md bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border border-[var(--cc-accent-border)]">
                        <span>Root Cause Verified</span>
                      </span>
                    )}
                  </div>
                  <h2 className="text-sm sm:text-base font-semibold text-[var(--cc-text)]">{inc.title}</h2>
                  <p className="text-xs text-[var(--cc-text-secondary)] line-clamp-2">{inc.description}</p>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] font-mono text-[var(--cc-text-muted)]">
                    <span>Trace: {inc.trace_id}</span>
                    <span className="inline-flex items-center gap-1">
                      <GitCommit className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                      {inc.bad_sha.slice(0, 10)} ({inc.active_artifact_id})
                    </span>
                    <span>Owner: {inc.owner_team}</span>
                    <span className="inline-flex items-center gap-1">
                      <Clock className="w-3.5 h-3.5" aria-hidden="true" />
                      {new Date(inc.detected_at).toLocaleString()}
                    </span>
                  </div>
                </div>

                <div className="shrink-0">
                  <button
                    type="button"
                    onClick={() => onOpenIncident(inc.incident_id)}
                    className="min-h-[44px] w-full sm:w-auto inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold"
                  >
                    <span>Open in Workspace</span>
                    <ArrowRight className="w-4 h-4" aria-hidden="true" />
                  </button>
                </div>
              </article>
            );
          })}
        </div>
      )}
    </div>
  );
};
