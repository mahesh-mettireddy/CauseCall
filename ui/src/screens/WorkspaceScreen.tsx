import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CanonicalEventEnvelope,
  DemoSessionInfo,
  IncidentRecord,
  OperationRecord,
  ProposalRecord,
  SandboxRegressionResult,
  TypedArtifact,
  VoiceState,
} from '../contracts';
import { EvidenceCard, SSEEvent, TrustSummary } from '../types';
import {
  CauseCallApiError,
  createProposal,
  getIncidentDetail,
  listIncidents,
  submitIncidentTurn,
  subscribeIncidentEvents,
  VoiceLiveStatusInfo,
} from '../api';
import { ArtifactCard } from '../components/ArtifactCatalogue';
import { ApprovalCard } from '../components/ApprovalCard';
import { EvidenceCardItem } from '../components/EvidenceCardItem';
import { ProofModal } from '../components/ProofModal';
import { IncidentStatusBadge, SeverityBadge, VerificationBadge } from '../components/StatusBadges';
import { TimelineStream } from '../components/TimelineStream';
import { TrustMeter } from '../components/TrustMeter';
import { VoiceLiveBar } from '../components/VoiceLiveBar';
import {
  AlertCircle,
  Download,
  FileSearch,
  FlaskConical,
  ListFilter,
  PanelRightClose,
  PanelRightOpen,
  RefreshCw,
  Send,
  ShieldCheck,
  Square,
  X,
} from 'lucide-react';

interface ChatThreadEntry {
  id: string;
  role: 'user' | 'assistant' | 'system';
  text: string;
  ts: string;
  verificationLevel?: string | null;
  artifacts?: TypedArtifact[];
  modality?: 'text' | 'voice';
}

interface WorkspaceScreenProps {
  session: DemoSessionInfo | null;
  selectedIncidentId: string | null;
  voiceStatusInfo: VoiceLiveStatusInfo | null;
  defaultTargetRepo?: string;
  defaultJiraProject?: string;
  onSelectIncident: (id: string | null) => void;
  onNavigateSandbox: () => void;
  onNavigateIncidents: () => void;
  onOpenAuditDrawer: (incidentId?: string) => void;
  onOpenSessionModal: () => void;
  onVoiceStateChange: (state: VoiceState, nativeLive: boolean) => void;
}

function mapEvidenceToCards(
  artifacts: TypedArtifact[],
  rawEvidence: Array<Record<string, any>>
): EvidenceCard[] {
  const cards: EvidenceCard[] = [];
  for (const ev of rawEvidence) {
    if (ev && typeof ev === 'object' && ev.card_id && ev.claim) {
      cards.push(ev as EvidenceCard);
    }
  }
  for (const art of artifacts) {
    if (art.kind === 'evidence_card') {
      const d = art.data || {};
      if (d.card && typeof d.card === 'object') {
        cards.push(d.card as EvidenceCard);
      } else {
        cards.push({
          card_id: String(d.card_id || art.artifact_id),
          specialist: String(d.specialist || 'EvidencePort'),
          source_type: (d.source_type as EvidenceCard['source_type']) || 'log',
          pointer: (d.pointer as Record<string, any>) || { source_id: art.provenance_key || art.artifact_id },
          snippet: String(d.snippet || art.summary || ''),
          claim: String(d.claim || art.title),
          stance: (d.stance as EvidenceCard['stance']) || 'supports',
          observed_at: String(d.observed_at || art.created_at),
          verification: {
            status: d.status === 'dropped' ? 'dropped' : 'verified',
            reason: String(d.reason || art.summary),
            evidence_level: (d.evidence_level as any) || 'SOURCE_VALIDATED',
            provenance_key: art.provenance_key,
          },
        });
      }
    }
  }
  return cards;
}

function buildHandoverMarkdown(
  incident: IncidentRecord,
  artifacts: TypedArtifact[],
  proposals: ProposalRecord[],
  operations: OperationRecord[],
  verifications: SandboxRegressionResult[]
): string {
  const verifiedReceipts = operations.flatMap((o) => o.receipts || []);
  const pendingProps = proposals.filter((p) => p.status === 'pending');
  const lines = [
    `# CauseCall Incident Handover — ${incident.incident_id}`,
    `- **Title**: ${incident.title}`,
    `- **Status**: ${incident.status} (revision ${incident.revision})`,
    `- **Severity**: ${incident.severity} | **Owner**: ${incident.owner_team}`,
    `- **Trace ID**: ${incident.trace_id} | **Bad SHA**: ${incident.bad_sha}${incident.fixed_sha ? ` | **Fixed SHA**: ${incident.fixed_sha}` : ''}`,
    `- **Active Artifact**: ${incident.active_artifact_id}`,
    '',
    '## Confirmed Facts & Verified Evidence',
    ...(artifacts.length > 0
      ? artifacts.slice(0, 10).map((a) => `- [${a.verification_level || 'recorded'}] **${a.title}** (${a.kind}): ${a.summary}`)
      : ['- No verified artifacts recorded yet.']),
    '',
    '## Confirmed External Receipts',
    ...(verifiedReceipts.length > 0
      ? verifiedReceipts.map(
          (r) => `- ${r.provider} \`${r.external_id}\` (${r.verified_via_get ? 'GET verified' : r.status}) — ${r.external_url}`
        )
      : ['- No external write receipts committed.']),
    '',
    '## Proposed (Unconfirmed) Actions',
    ...(pendingProps.length > 0
      ? pendingProps.map((p) => `- [${p.status}] ${p.proposal_id} (${p.challenge_id}): ${p.action_kind} — expires ${p.expires_at}`)
      : ['- None pending.']),
    '',
    '## Regression Verification',
    ...(verifications.length > 0
      ? verifications.map(
          (v) => `- ${v.passed ? 'PASSED' : 'FAILED'} on ${v.runtime_sha} (${v.pytest_summary}) — trace ${v.trace_id}`
        )
      : ['- Not yet verified on fixed artifact.']),
    '',
    '## Open Work',
    incident.status === 'RESOLVED'
      ? '- Incident verified and resolved. No open remediation remaining.'
      : `- Continue investigation / approval / fixed verification from state ${incident.status}.`,
  ];
  return lines.join('\n');
}

export const WorkspaceScreen: React.FC<WorkspaceScreenProps> = ({
  session,
  selectedIncidentId,
  voiceStatusInfo,
  defaultTargetRepo = 'mahesh-mettireddy/causecall',
  defaultJiraProject = 'CAUSE',
  onSelectIncident,
  onNavigateSandbox,
  onNavigateIncidents,
  onOpenAuditDrawer,
  onOpenSessionModal,
  onVoiceStateChange,
}) => {
  const [recentIncidents, setRecentIncidents] = useState<IncidentRecord[]>([]);
  const [loadingList, setLoadingList] = useState(false);
  const [incident, setIncident] = useState<IncidentRecord | null>(null);
  const [artifacts, setArtifacts] = useState<TypedArtifact[]>([]);
  const [events, setEvents] = useState<CanonicalEventEnvelope[]>([]);
  const [proposals, setProposals] = useState<ProposalRecord[]>([]);
  const [operations, setOperations] = useState<OperationRecord[]>([]);
  const [verifications, setVerifications] = useState<SandboxRegressionResult[]>([]);
  const [rawEvidence, setRawEvidence] = useState<Array<Record<string, any>>>([]);
  const [reportTrust, setReportTrust] = useState<TrustSummary | undefined>(undefined);
  const [thread, setThread] = useState<ChatThreadEntry[]>([]);
  const [composerText, setComposerText] = useState('');
  const [selectedContextArtifactId, setSelectedContextArtifactId] = useState<string>('');
  const [sendingTurn, setSendingTurn] = useState(false);
  const [turnError, setTurnError] = useState<string | null>(null);
  const [inspectedCard, setInspectedCard] = useState<EvidenceCard | null>(null);
  const [desktopInspectorOpen, setDesktopInspectorOpen] = useState(true);
  const [mobileRailOpen, setMobileRailOpen] = useState(false);
  const [mobileInspectorOpen, setMobileInspectorOpen] = useState(false);
  const [inspectorTab, setInspectorTab] = useState<'evidence' | 'trace' | 'receipts'>('evidence');
  const [voiceFeedback, setVoiceFeedback] = useState<{
    accepted: boolean;
    intent: string;
    reason: string;
    transcript: string;
  } | null>(null);
  const [handoverCopied, setHandoverCopied] = useState(false);

  const turnAbortRef = useRef<AbortController | null>(null);
  const threadEndRef = useRef<HTMLDivElement>(null);

  const loadRecentIncidents = useCallback(async () => {
    setLoadingList(true);
    try {
      const items = await listIncidents({ limit: 25 });
      setRecentIncidents(items);
    } catch {
      // Non-blocking: backend may have no session yet or be unreachable
    } finally {
      setLoadingList(false);
    }
  }, []);

  const loadIncidentBundle = useCallback(async (id: string) => {
    try {
      const detail = await getIncidentDetail(id);
      setIncident(detail.incident);
      setArtifacts(detail.artifacts || []);
      setEvents(detail.events || []);
      setProposals(detail.proposals || []);
      setOperations(detail.operations || []);
      setVerifications(detail.verifications || []);
      setRawEvidence(detail.evidence || []);
      setReportTrust(detail.report?.trust);

      const rebuiltThread: ChatThreadEntry[] = [];
      for (const evt of detail.events || []) {
        if (evt.type === 'transcript_final' && evt.payload?.text) {
          rebuiltThread.push({
            id: evt.event_id,
            role: evt.payload.role === 'user' ? 'user' : 'assistant',
            text: String(evt.payload.text),
            ts: evt.ts,
            modality: evt.payload.modality === 'voice' ? 'voice' : 'text',
          });
        } else if (evt.type === 'report_ready' && evt.payload?.summary) {
          rebuiltThread.push({
            id: evt.event_id,
            role: 'assistant',
            text: String(evt.payload.summary),
            ts: evt.ts,
            verificationLevel: String(evt.payload.policy_action || 'verified'),
          });
        }
      }
      setThread(rebuiltThread);
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Unable to load incident details');
    }
  }, []);

  useEffect(() => {
    if (session?.session_id) {
      loadRecentIncidents();
    }
  }, [loadRecentIncidents, session?.session_id]);

  useEffect(() => {
    if (!selectedIncidentId) {
      setIncident(null);
      setArtifacts([]);
      setEvents([]);
      setProposals([]);
      setOperations([]);
      setVerifications([]);
      setRawEvidence([]);
      setThread([]);
      return;
    }
    loadIncidentBundle(selectedIncidentId);

    const unsubscribe = subscribeIncidentEvents(
      selectedIncidentId,
      (evt) => {
        setIncident((current) => {
          // Ignore stale revision events except persisted historical receipts
          if (
            current &&
            evt.revision < current.revision &&
            evt.type !== 'effect_verified' &&
            evt.type !== 'incident_resolved'
          ) {
            return current;
          }
          return current;
        });
        setEvents((prev) => {
          if (prev.some((e) => e.event_id === evt.event_id || (e.seq > 0 && e.seq === evt.seq))) {
            return prev;
          }
          return [...prev, evt];
        });
        if (
          [
            'report_ready',
            'proposal_ready',
            'proposal_invalidated',
            'decision_recorded',
            'operation_reserved',
            'effect_verified',
            'effect_failed',
            'effect_unknown',
            'regression_completed',
            'incident_resolved',
          ].includes(evt.type)
        ) {
          loadIncidentBundle(selectedIncidentId);
        }
      },
      undefined,
      0
    );

    return () => unsubscribe();
  }, [selectedIncidentId, loadIncidentBundle]);

  useEffect(() => {
    threadEndRef.current?.scrollIntoView({ behavior: 'auto' });
  }, [thread.length]);

  const activeProposal = useMemo(() => {
    if (proposals.length === 0) return null;
    const pending = [...proposals].reverse().find((p) => p.status === 'pending');
    return pending || proposals[proposals.length - 1];
  }, [proposals]);

  const activeOperation = useMemo(() => {
    if (operations.length === 0) return null;
    return operations[operations.length - 1];
  }, [operations]);

  const evidenceCards = useMemo(
    () => mapEvidenceToCards(artifacts, rawEvidence),
    [artifacts, rawEvidence]
  );

  const timelineEvents: SSEEvent[] = useMemo(
    () =>
      events.map((e) => ({
        seq: e.seq,
        ts: e.ts,
        type: e.type,
        data: e.payload,
      })),
    [events]
  );

  const handleSendTurn = async (overrideText?: string) => {
    const text = (overrideText ?? composerText).trim();
    if (!text || !incident || sendingTurn) return;
    if (session?.role !== 'reviewer') {
      setTurnError('Guest read-only sessions cannot run new investigation turns. Switch to Reviewer.');
      return;
    }

    setTurnError(null);
    setSendingTurn(true);
    if (!overrideText) setComposerText('');

    const optimisticUser: ChatThreadEntry = {
      id: `local-${Date.now()}`,
      role: 'user',
      text,
      ts: new Date().toISOString(),
      modality: 'text',
    };
    setThread((prev) => [...prev, optimisticUser]);

    turnAbortRef.current?.abort();
    const abortCtrl = new AbortController();
    turnAbortRef.current = abortCtrl;
    try {
      const resp = await submitIncidentTurn(
        incident.incident_id,
        {
          message: text,
          selected_artifact_id: selectedContextArtifactId || undefined,
          expected_revision: incident.revision,
          client_request_id:
            typeof crypto !== 'undefined' && crypto.randomUUID
              ? crypto.randomUUID()
              : `turn-${Date.now()}`,
          modality: 'text',
        },
        abortCtrl.signal
      );
      setThread((prev) => [
        ...prev,
        {
          id: resp.turn_id,
          role: 'assistant',
          text: resp.assistant_message,
          ts: new Date().toISOString(),
          verificationLevel: resp.abstention_reason ? 'abstain' : 'verified',
          artifacts: resp.artifacts,
          modality: 'text',
        },
      ]);
      await loadIncidentBundle(incident.incident_id);
      await loadRecentIncidents();
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        setTurnError('Turn cancelled before completion.');
        return;
      }
      if (err instanceof CauseCallApiError && err.status === 409) {
        await loadIncidentBundle(incident.incident_id);
      }
      setTurnError(err instanceof Error ? err.message : 'Failed to submit turn');
    } finally {
      if (turnAbortRef.current === abortCtrl) {
        turnAbortRef.current = null;
      }
      setSendingTurn(false);
    }
  };

  const handleCancelTurn = () => {
    turnAbortRef.current?.abort();
    setSendingTurn(false);
  };

  const handleDraftProposal = async () => {
    if (!incident) return;
    setTurnError(null);
    try {
      await createProposal(incident.incident_id, {
        action_kind: 'composite_remediation',
        severity: incident.severity,
        assignee: incident.owner_assignee || 'oncall-sre',
        owner_team: incident.owner_team || 'team-payments',
        title: `Remediate ${incident.title}`.slice(0, 180),
        description: `Create GitHub issue, Jira ticket, remediation PR, and stage fixed artifact for ${incident.incident_id}.`,
        target_repo: defaultTargetRepo,
        target_jira_project: defaultJiraProject,
        fixed_artifact_id: 'fixed',
        expected_incident_revision: incident.revision,
      });
      await loadIncidentBundle(incident.incident_id);
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Unable to draft proposal');
    }
  };

  const handleExportHandover = async () => {
    if (!incident) return;
    const md = buildHandoverMarkdown(incident, artifacts, proposals, operations, verifications);
    try {
      await navigator.clipboard?.writeText(md);
      setHandoverCopied(true);
      window.setTimeout(() => setHandoverCopied(false), 2500);
    } catch {
      const blob = new Blob([md], { type: 'text/markdown' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${incident.incident_id}-handover.md`;
      a.click();
      URL.revokeObjectURL(url);
    }
  };

  const inspectorContent = (
    <div className="flex flex-col h-full bg-[#18212E]">
      <div className="p-3 border-b border-[#2A3649] flex items-center justify-between gap-2">
        <div role="tablist" aria-label="Inspector views" className="flex items-center gap-1">
          {(['evidence', 'trace', 'receipts'] as const).map((tab) => (
            <button
              key={tab}
              role="tab"
              type="button"
              aria-selected={inspectorTab === tab}
              onClick={() => setInspectorTab(tab)}
              className={`min-h-[36px] px-2.5 py-1 rounded-lg text-xs font-semibold capitalize transition-colors ${
                inspectorTab === tab
                  ? 'bg-[#4F46E5] text-white'
                  : 'text-slate-300 hover:bg-[#10151E]'
              }`}
            >
              {tab}
            </button>
          ))}
        </div>
        {incident && (
          <button
            type="button"
            onClick={() => onOpenAuditDrawer(incident.incident_id)}
            className="min-h-[36px] px-2.5 py-1 rounded-lg bg-[#10151E] hover:bg-slate-800 text-[#818CF8] border border-[#2A3649] text-xs font-medium"
          >
            Audit Ledger
          </button>
        )}
      </div>

      <div className="flex-1 overflow-y-auto p-3 space-y-3">
        {!incident ? (
          <div className="text-xs text-slate-300 p-4 rounded-xl bg-[#10151E] border border-[#2A3649] text-center">
            Select or create an incident in Sandbox to inspect grounded evidence, source diffs, and audit receipts.
          </div>
        ) : inspectorTab === 'evidence' ? (
          <>
            {reportTrust && <TrustMeter trust={reportTrust} />}
            {evidenceCards.length === 0 ? (
              <div className="text-xs text-slate-300 p-4 rounded-xl bg-[#10151E] border border-[#2A3649]">
                No verified evidence cards collected yet. Ask CauseCall to investigate this incident.
              </div>
            ) : (
              evidenceCards.map((card) => (
                <EvidenceCardItem key={card.card_id} card={card} onInspect={setInspectedCard} />
              ))
            )}
          </>
        ) : inspectorTab === 'trace' ? (
          <TimelineStream events={timelineEvents} />
        ) : (
          <div className="space-y-3">
            {operations.flatMap((op) => op.receipts || []).length === 0 ? (
              <div className="text-xs text-slate-300 p-4 rounded-xl bg-[#10151E] border border-[#2A3649]">
                No external receipts recorded yet. Receipts appear only after approved execution and GET verification.
              </div>
            ) : (
              operations.flatMap((op) => op.receipts || []).map((rec) => (
                <div key={rec.receipt_id} className="p-3 rounded-xl bg-[#10151E] border border-[#2A3649] text-xs space-y-1">
                  <div className="font-mono font-semibold text-slate-100">
                    {rec.provider} • {rec.external_id}
                  </div>
                  <div className="text-slate-300">
                    Status: {rec.status} • GET Verified: {String(rec.verified_via_get)}
                  </div>
                  <div className="text-[11px] font-mono text-slate-400">Observed: {rec.observed_at}</div>
                </div>
              ))
            )}
          </div>
        )}
      </div>
    </div>
  );

  const railContent = (
    <div className="flex flex-col h-full bg-[#18212E]">
      <div className="p-3 border-b border-[#2A3649] flex items-center justify-between">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
          Recent Incidents
        </h2>
        <button
          type="button"
          onClick={loadRecentIncidents}
          aria-label="Refresh incidents"
          className="min-w-[36px] min-h-[36px] flex items-center justify-center rounded-lg text-slate-300 hover:bg-[#10151E]"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loadingList ? 'animate-spin' : ''}`} aria-hidden="true" />
        </button>
      </div>
      <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
        {recentIncidents.length === 0 ? (
          <div className="p-3 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-300 space-y-2">
            <p>No active incidents yet.</p>
            <button
              type="button"
              onClick={onNavigateSandbox}
              className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white font-semibold text-xs"
            >
              Try Sandbox
            </button>
          </div>
        ) : (
          recentIncidents.map((item) => {
            const active = item.incident_id === incident?.incident_id;
            return (
              <button
                key={item.incident_id}
                type="button"
                onClick={() => {
                  onSelectIncident(item.incident_id);
                  setMobileRailOpen(false);
                }}
                className={`w-full text-left p-2.5 rounded-lg border transition-colors ${
                  active
                    ? 'bg-[#6366F1]/15 border-[#6366F1] text-white'
                    : 'bg-[#10151E] border-[#2A3649] text-slate-200 hover:border-slate-500'
                }`}
              >
                <div className="flex items-center justify-between gap-1 mb-1">
                  <span className="font-mono text-[11px] font-semibold text-[#818CF8] truncate">
                    {item.incident_id}
                  </span>
                  <span className="text-[11px] font-mono text-slate-300">{item.severity}</span>
                </div>
                <div className="text-xs font-medium line-clamp-2">{item.title}</div>
                <div className="text-[11px] font-mono text-slate-400 mt-1 truncate">
                  {item.status} • rev {item.revision}
                </div>
              </button>
            );
          })
        )}
      </div>
      <div className="p-2.5 border-t border-[#2A3649]">
        <button
          type="button"
          onClick={onNavigateIncidents}
          className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
        >
          All Incidents
        </button>
      </div>
    </div>
  );

  return (
    <div className="flex-1 flex min-h-0 max-w-full overflow-x-clip">
      {/* Desktop Left Incident Rail (220px) */}
      <aside aria-label="Incident list" className="hidden lg:block w-[220px] shrink-0 border-r border-[#2A3649]">
        {railContent}
      </aside>

      {/* Center Conversation & Action Workspace */}
      <section aria-label="Incident workspace" className="flex-1 min-w-0 flex flex-col bg-[#10151E]">
        {/* Mobile Controls + Incident Header */}
        <div className="px-4 py-3 border-b border-[#2A3649] bg-[#18212E]/80 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <button
              type="button"
              onClick={() => setMobileRailOpen(true)}
              className="lg:hidden min-h-[44px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-200"
            >
              <ListFilter className="w-4 h-4" aria-hidden="true" />
              <span>Incidents</span>
            </button>

            {incident ? (
              <div className="flex flex-wrap items-center gap-2 min-w-0">
                <span className="font-mono text-xs font-bold text-[#818CF8]">{incident.incident_id}</span>
                <h1 className="text-sm sm:text-base font-semibold text-slate-100 truncate max-w-md">
                  {incident.title}
                </h1>
                <IncidentStatusBadge status={incident.status} />
                <SeverityBadge severity={incident.severity} />
                <span className="text-xs font-mono text-slate-300 px-2 py-0.5 rounded bg-[#10151E] border border-[#2A3649]">
                  rev {incident.revision} • artifact:{incident.active_artifact_id}
                </span>
              </div>
            ) : (
              <h1 className="text-base font-semibold text-slate-100">CauseCall Investigation Workspace</h1>
            )}
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            {incident && (
              <>
                {!activeProposal && incident.status !== 'RESOLVED' && session?.role === 'reviewer' && (
                  <button
                    type="button"
                    onClick={handleDraftProposal}
                    className="min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold"
                  >
                    <ShieldCheck className="w-4 h-4" aria-hidden="true" />
                    <span>Draft Action Proposal</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={handleExportHandover}
                  className="min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
                >
                  <Download className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
                  <span>{handoverCopied ? 'Handover Copied' : 'Handover'}</span>
                </button>
              </>
            )}

            <button
              type="button"
              onClick={() => setMobileInspectorOpen(true)}
              className="lg:hidden min-h-[44px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-200"
            >
              <FileSearch className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              <span>Evidence</span>
            </button>

            <button
              type="button"
              onClick={() => setDesktopInspectorOpen((v) => !v)}
              aria-label={desktopInspectorOpen ? 'Collapse evidence inspector' : 'Expand evidence inspector'}
              className="hidden lg:inline-flex min-w-[40px] min-h-[40px] items-center justify-center rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649]"
            >
              {desktopInspectorOpen ? (
                <PanelRightClose className="w-4 h-4" aria-hidden="true" />
              ) : (
                <PanelRightOpen className="w-4 h-4" aria-hidden="true" />
              )}
            </button>
          </div>
        </div>

        {/* Thread + Artifacts + Approval */}
        <div className="flex-1 overflow-y-auto p-4 space-y-4">
          {!incident ? (
            <div className="max-w-2xl mx-auto my-8 rounded-2xl border border-[#2A3649] bg-[#18212E] p-6 space-y-4">
              <div className="flex items-center gap-2 text-[#818CF8] font-mono text-xs font-semibold">
                <FlaskConical className="w-4 h-4" aria-hidden="true" />
                <span>SYNTHETIC TRANSFERS INCIDENT LAB</span>
              </div>
              <h2 className="text-xl font-semibold text-slate-100">
                Every incident has a cause. Just ask.
              </h2>
              <p className="text-sm text-slate-300 leading-relaxed">
                Start in the synthetic Sandbox to trigger a real HTTP transfer failure against{' '}
                <code className="text-[#818CF8]">transfers-demo-app</code> (e.g. the{' '}
                <code className="text-slate-100">00:30 IST / 19:00 UTC</code> cutoff boundary), then ask CauseCall
                via voice or text to trace logs, inspect the exact Git commit SHA, propose a canonical action, and verify
                the fix with a before/after regression run.
              </p>
              <div className="p-3 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-300 space-y-1">
                <div className="font-semibold text-slate-100">Example questions once an incident is active:</div>
                <p className="font-mono text-[#818CF8]">
                  &ldquo;Why did this 00:30 IST same-day transfer fail? Check logs, cutoff.py, and SOP DOC-CUTOFF-01.&rdquo;
                </p>
              </div>
              <div className="flex flex-wrap gap-3 pt-1">
                <button
                  type="button"
                  onClick={onNavigateSandbox}
                  className="min-h-[44px] inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-sm font-semibold transition-colors"
                >
                  <FlaskConical className="w-4 h-4" aria-hidden="true" />
                  <span>Try Sandbox</span>
                </button>
                <button
                  type="button"
                  onClick={onNavigateIncidents}
                  className="min-h-[44px] inline-flex items-center gap-2 px-4 py-2.5 rounded-xl bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-sm font-medium transition-colors"
                >
                  <span>Browse Scoped Incidents</span>
                </button>
              </div>
            </div>
          ) : (
            <>
              {/* Incident Context Summary Banner */}
              <div className="rounded-xl border border-[#2A3649] bg-[#18212E] p-3.5 text-xs space-y-1.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-slate-300">
                    Trace <strong className="text-slate-100">{incident.trace_id}</strong> • Bad SHA{' '}
                    <strong className="text-[#818CF8]">{incident.bad_sha.slice(0, 12)}</strong>
                    {incident.fixed_sha && (
                      <>
                        {' '}
                        • Fixed SHA <strong className="text-[#22C55E]">{incident.fixed_sha.slice(0, 12)}</strong>
                      </>
                    )}
                  </span>
                  {incident.policy_action && <VerificationBadge level={incident.policy_action} />}
                </div>
                <p className="text-slate-200 leading-relaxed">{incident.description}</p>
              </div>

              {/* Action Proposal & Canonical Readback Card */}
              <ApprovalCard
                incident={incident}
                proposal={activeProposal}
                operation={activeOperation}
                verifications={verifications}
                session={session}
                voiceFeedback={voiceFeedback}
                onUpdated={() => loadIncidentBundle(incident.incident_id)}
                onOpenSessionModal={onOpenSessionModal}
              />

              {/* Streamed Artifacts */}
              {artifacts.length > 0 && (
                <div className="space-y-3">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                    Grounded Artifacts ({artifacts.length})
                  </h2>
                  <div className="grid grid-cols-1 gap-3">
                    {artifacts.map((art) => (
                      <ArtifactCard
                        key={art.artifact_id}
                        artifact={art}
                        onInspectEvidence={setInspectedCard}
                        onJumpToInspector={(tab) => {
                          setInspectorTab(tab);
                          setDesktopInspectorOpen(true);
                        }}
                      />
                    ))}
                  </div>
                </div>
              )}

              {/* Conversation Thread */}
              {thread.length > 0 && (
                <div className="space-y-3">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300">
                    Investigation Thread
                  </h2>
                  {thread.map((msg) => (
                    <div
                      key={msg.id}
                      className={`rounded-xl p-3.5 border text-sm space-y-2 ${
                        msg.role === 'user'
                          ? 'bg-[#18212E] border-[#6366F1]/50 ml-0 sm:ml-8'
                          : 'bg-[#121A26] border-[#2A3649] mr-0 sm:mr-8'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-mono font-semibold text-[#818CF8]">
                          {msg.role === 'user' ? 'Operator' : 'CauseCall'} {msg.modality === 'voice' ? '(Voice)' : ''}
                        </span>
                        <div className="flex items-center gap-2">
                          {msg.verificationLevel && <VerificationBadge level={msg.verificationLevel} />}
                          <span className="font-mono text-slate-400">
                            {new Date(msg.ts).toLocaleTimeString()}
                          </span>
                        </div>
                      </div>
                      <p className="text-slate-100 text-sm whitespace-pre-wrap leading-relaxed">{msg.text}</p>
                      {msg.artifacts && msg.artifacts.length > 0 && (
                        <div className="space-y-2 pt-2">
                          {msg.artifacts.map((art) => (
                            <ArtifactCard
                              key={art.artifact_id}
                              artifact={art}
                              onInspectEvidence={setInspectedCard}
                            />
                          ))}
                        </div>
                      )}
                    </div>
                  ))}
                </div>
              )}
              <div ref={threadEndRef} />
            </>
          )}
        </div>

        {/* Sticky Voice + Text Composer */}
        <div className="sticky bottom-0 z-20 border-t border-[#2A3649] bg-[#10151E]/95 backdrop-blur px-4 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] space-y-2.5">
          <VoiceLiveBar
            session={session}
            incidentId={incident?.incident_id || null}
            pendingProposal={activeProposal}
            voiceStatusInfo={voiceStatusInfo}
            onVoiceStateChange={onVoiceStateChange}
            onUserTranscriptFinal={(text) => {
              setThread((prev) => [
                ...prev,
                {
                  id: `voice-u-${Date.now()}`,
                  role: 'user',
                  text,
                  ts: new Date().toISOString(),
                  modality: 'voice',
                },
              ]);
            }}
            onAssistantTranscriptFinal={(text) => {
              setThread((prev) => [
                ...prev,
                {
                  id: `voice-a-${Date.now()}`,
                  role: 'assistant',
                  text,
                  ts: new Date().toISOString(),
                  modality: 'voice',
                },
              ]);
            }}
            onProposalReadback={() => {
              if (incident) loadIncidentBundle(incident.incident_id);
            }}
            onConfirmationFeedback={(fb) => {
              setVoiceFeedback(fb);
              if (fb.accepted && incident) {
                loadIncidentBundle(incident.incident_id);
              }
            }}
            onToolEvent={() => {
              if (incident) loadIncidentBundle(incident.incident_id);
            }}
            onFallbackToText={(corrected) => setComposerText(corrected)}
          />

          {turnError && (
            <div role="alert" className="p-2.5 rounded-lg bg-rose-950/70 border border-[#EF4444]/60 text-xs text-rose-200 flex items-center gap-2">
              <AlertCircle className="w-4 h-4 text-[#EF4444] shrink-0" aria-hidden="true" />
              <span>{turnError}</span>
            </div>
          )}

          {incident && (
            <div className="flex flex-col sm:flex-row gap-2 items-stretch sm:items-end">
              <div className="flex-1 space-y-1.5">
                {artifacts.length > 0 && (
                  <div className="flex items-center gap-2 text-xs">
                    <label htmlFor="artifact-context-select" className="text-slate-300 shrink-0">
                      Context Artifact:
                    </label>
                    <select
                      id="artifact-context-select"
                      value={selectedContextArtifactId}
                      onChange={(e) => setSelectedContextArtifactId(e.target.value)}
                      className="min-h-[32px] px-2 py-1 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-200 max-w-full"
                    >
                      <option value="">All scoped evidence</option>
                      {artifacts.map((a) => (
                        <option key={a.artifact_id} value={a.artifact_id}>
                          {a.title} ({a.kind})
                        </option>
                      ))}
                    </select>
                  </div>
                )}

                <label htmlFor="workspace-composer-input" className="sr-only">
                  Ask CauseCall about this incident
                </label>
                <textarea
                  id="workspace-composer-input"
                  rows={2}
                  value={composerText}
                  onChange={(e) => setComposerText(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter' && !e.shiftKey) {
                      e.preventDefault();
                      handleSendTurn();
                    }
                  }}
                  placeholder={
                    session?.role === 'reviewer'
                      ? 'Ask CauseCall to investigate logs, commit SHAs, or draft a remediation proposal…'
                      : 'Read-only guest mode — switch to Reviewer session to run turns'
                  }
                  className="w-full p-2.5 rounded-xl bg-[#18212E] border border-[#2A3649] text-sm text-slate-100 placeholder:text-slate-400 resize-none"
                />
              </div>

              <div className="flex items-center gap-2">
                {sendingTurn ? (
                  <button
                    type="button"
                    onClick={handleCancelTurn}
                    className="min-h-[44px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#DC2626] hover:bg-red-700 text-white text-xs font-semibold"
                  >
                    <Square className="w-4 h-4" aria-hidden="true" />
                    <span>Stop</span>
                  </button>
                ) : (
                  <button
                    type="button"
                    disabled={!composerText.trim() || session?.role !== 'reviewer'}
                    onClick={() => handleSendTurn()}
                    className="min-h-[44px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold disabled:opacity-40"
                  >
                    <Send className="w-4 h-4" aria-hidden="true" />
                    <span>Ask CauseCall</span>
                  </button>
                )}
              </div>
            </div>
          )}
        </div>
      </section>

      {/* Desktop Right Evidence & Audit Inspector (360px collapsible) */}
      {desktopInspectorOpen && (
        <aside
          aria-label="Evidence and audit inspector"
          className="hidden lg:block w-[360px] shrink-0 border-l border-[#2A3649]"
        >
          {inspectorContent}
        </aside>
      )}

      {/* Mobile Left Incidents Drawer */}
      {mobileRailOpen && (
        <div
          className="fixed inset-0 z-50 lg:hidden flex bg-black/75"
          onClick={() => setMobileRailOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Incident rail"
        >
          <div className="w-72 max-w-[85vw] h-full border-r border-[#2A3649] flex flex-col bg-[#18212E]" onClick={(e) => e.stopPropagation()}>
            <div className="p-3 border-b border-[#2A3649] flex items-center justify-between">
              <span className="text-sm font-semibold text-slate-100">Incidents</span>
              <button
                type="button"
                onClick={() => setMobileRailOpen(false)}
                aria-label="Close incidents drawer"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-200 hover:bg-slate-800"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <div className="flex-1 overflow-hidden">{railContent}</div>
          </div>
        </div>
      )}

      {/* Mobile Bottom Sheet Inspector */}
      {mobileInspectorOpen && (
        <div
          className="fixed inset-0 z-50 lg:hidden flex items-end bg-black/75"
          onClick={() => setMobileInspectorOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Evidence inspector sheet"
        >
          <div
            className="w-full h-[78vh] rounded-t-2xl border-t border-[#2A3649] bg-[#18212E] flex flex-col overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-4 py-2.5 border-b border-[#2A3649] flex items-center justify-between">
              <span className="text-sm font-semibold text-slate-100">Evidence &amp; Audit Inspector</span>
              <button
                type="button"
                onClick={() => setMobileInspectorOpen(false)}
                aria-label="Close inspector sheet"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-200 hover:bg-slate-800"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <div className="flex-1 overflow-hidden">{inspectorContent}</div>
          </div>
        </div>
      )}

      <ProofModal card={inspectedCard} onClose={() => setInspectedCard(null)} />
    </div>
  );
};
