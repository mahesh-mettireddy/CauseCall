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
  onOpenIncident,
  onNavigateSandbox,
}) => {
  const [incidents, setIncidents] = useState<IncidentRecord[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState<'ALL' | IncidentStatus>('ALL');
  const [severityFilter, setSeverityFilter] = useState<'ALL' | Severity>('ALL');
  const [ownerFilter, setOwnerFilter] = useState('');
  const [searchQuery, setSearchQuery] = useState('');

  const fetchIncidents = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const rows = await listIncidents({
        status: statusFilter,
        severity: severityFilter,
        limit: 100,
      });
      setIncidents(rows);
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to load scoped incidents');
    } finally {
      setLoading(false);
    }
  }, [statusFilter, severityFilter]);

  useEffect(() => {
    if (session?.session_id) {
      fetchIncidents();
    }
  }, [fetchIncidents, session?.session_id]);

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
    <div className="max-w-6xl mx-auto w-full p-4 sm:p-6 space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-xl sm:text-2xl font-semibold text-slate-100">Scoped Incidents</h1>
          <p className="text-xs sm:text-sm text-slate-300 mt-0.5">
            Live session incidents persisted in transactional store. Prior verified resolutions always require revalidation for new failures.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={fetchIncidents}
            className="min-h-[44px] inline-flex items-center gap-1.5 px-3.5 py-2 rounded-xl bg-[#18212E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
          >
            <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} aria-hidden="true" />
            <span>Refresh</span>
          </button>
          <button
            type="button"
            onClick={onNavigateSandbox}
            className="min-h-[44px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold"
          >
            <FlaskConical className="w-4 h-4" aria-hidden="true" />
            <span>Try Sandbox</span>
          </button>
        </div>
      </div>

      {/* Filters */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3 bg-[#18212E] p-4 rounded-xl border border-[#2A3649]">
        <div>
          <label htmlFor="inc-search" className="block text-xs font-medium text-slate-300 mb-1">
            Search ID / Trace / SHA / Culprit
          </label>
          <div className="relative">
            <Search className="w-4 h-4 text-slate-400 absolute left-3 top-3" aria-hidden="true" />
            <input
              id="inc-search"
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filter incidents…"
              className="w-full min-h-[40px] pl-9 pr-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-100"
            />
          </div>
        </div>

        <div>
          <label htmlFor="inc-status" className="block text-xs font-medium text-slate-300 mb-1">
            Status
          </label>
          <select
            id="inc-status"
            value={statusFilter}
            onChange={(e) => setStatusFilter(e.target.value as 'ALL' | IncidentStatus)}
            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-100"
          >
            {ALL_STATUSES.map((st) => (
              <option key={st} value={st}>
                {st}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="inc-severity" className="block text-xs font-medium text-slate-300 mb-1">
            Severity
          </label>
          <select
            id="inc-severity"
            value={severityFilter}
            onChange={(e) => setSeverityFilter(e.target.value as 'ALL' | Severity)}
            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-100"
          >
            {ALL_SEVERITIES.map((sv) => (
              <option key={sv} value={sv}>
                {sv}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label htmlFor="inc-owner" className="block text-xs font-medium text-slate-300 mb-1">
            Owner Team / Assignee
          </label>
          <input
            id="inc-owner"
            type="text"
            value={ownerFilter}
            onChange={(e) => setOwnerFilter(e.target.value)}
            placeholder="e.g. team-payments"
            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-100"
          />
        </div>
      </div>

      {error && (
        <div role="alert" className="p-3 rounded-xl bg-rose-950/70 border border-[#EF4444]/60 text-xs text-rose-200">
          {error}
        </div>
      )}

      {/* Incident Cards or Empty State */}
      {filtered.length === 0 ? (
        <div className="rounded-2xl border border-[#2A3649] bg-[#18212E] p-8 text-center space-y-3">
          <h2 className="text-base font-semibold text-slate-100">
            {incidents.length === 0 ? 'No incidents recorded in this session' : 'No incidents match active filters'}
          </h2>
          <p className="text-xs sm:text-sm text-slate-300 max-w-lg mx-auto">
            CauseCall does not display fake static incidents. Run a real synthetic transfer in the Sandbox to
            generate a trace and live incident.
          </p>
          <div className="pt-2">
            <button
              type="button"
              onClick={onNavigateSandbox}
              className="min-h-[44px] inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-sm font-semibold"
            >
              <FlaskConical className="w-4 h-4" aria-hidden="true" />
              <span>Go to Sandbox</span>
            </button>
          </div>
        </div>
      ) : (
        <div className="space-y-3">
          {filtered.map((inc) => {
            const isPriorVerified = inc.status === 'RESOLVED' || Boolean(inc.verified_report_ref);
            return (
              <article
                key={inc.incident_id}
                className="rounded-xl border border-[#2A3649] bg-[#18212E] p-4 flex flex-col sm:flex-row sm:items-center justify-between gap-4"
              >
                <div className="space-y-2 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-mono text-xs font-bold text-[#818CF8]">{inc.incident_id}</span>
                    <IncidentStatusBadge status={inc.status} />
                    <SeverityBadge severity={inc.severity} />
                    {isPriorVerified && (
                      <span className="inline-flex items-center gap-1 text-[11px] font-mono px-2 py-0.5 rounded bg-amber-950/80 text-amber-200 border border-[#F59E0B]/50">
                        <AlertTriangle className="w-3 h-3 text-[#F59E0B]" aria-hidden="true" />
                        <span>Prior Verified Resolution — Needs Revalidation for New Failures</span>
                      </span>
                    )}
                  </div>
                  <h2 className="text-sm sm:text-base font-semibold text-slate-100">{inc.title}</h2>
                  <p className="text-xs text-slate-300 line-clamp-2">{inc.description}</p>
                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] font-mono text-slate-300">
                    <span>Trace: {inc.trace_id}</span>
                    <span className="inline-flex items-center gap-1">
                      <GitCommit className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
                      {inc.bad_sha.slice(0, 10)} ({inc.active_artifact_id})
                    </span>
                    <span>Owner: {inc.owner_team}</span>
                    <span className="inline-flex items-center gap-1">
                      <Clock className="w-3.5 h-3.5" aria-hidden="true" />
                      Detected: {inc.detected_at}
                    </span>
                  </div>
                </div>

                <div className="shrink-0">
                  <button
                    type="button"
                    onClick={() => onOpenIncident(inc.incident_id)}
                    className="min-h-[44px] w-full sm:w-auto inline-flex items-center justify-center gap-2 px-4 py-2 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold"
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
