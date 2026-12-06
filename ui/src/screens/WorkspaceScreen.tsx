import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  CanonicalEventEnvelope,
  DemoSessionInfo,
  IncidentRecord,
  IndependentVerificationSummary,
  OperationRecord,
  ProposalRecord,
  RoutingDecision,
  SandboxRegressionResult,
  TypedArtifact,
  VoiceState,
} from '../contracts';
import {
  EvidenceCard,
  SSEEvent,
  SteeringAction,
  TrustSummary,
  TurnMeasurements,
  UploadedAttachment,
} from '../types';
import {
  attachFilesToIncident,
  CauseCallApiError,
  createIncident,
  createProposal,
  executeSandboxTransaction,
  exportIncidentReport,
  getIncidentDetail,
  pauseIncident,
  reconcileOperation,
  resumeIncident,
  SessionLifecycleState,
  stopIncident,
  submitIncidentTurn,
  submitProposalDecision,
  subscribeIncidentEvents,
  uploadIngestFile,
  verifyIncidentClose,
  VoiceLiveStatusInfo,
} from '../api';
import { ArtifactCard } from '../components/ArtifactCatalogue';
import { ApprovalCard } from '../components/ApprovalCard';
import { EvidenceCardItem } from '../components/EvidenceCardItem';
import { ProofModal } from '../components/ProofModal';
import { IncidentStatusBadge, SeverityBadge, VerificationBadge } from '../components/StatusBadges';
import { TimelineStream } from '../components/TimelineStream';
import { TrustMeter } from '../components/TrustMeter';
import { VoiceLiveBar, VoiceTranscriptEvent } from '../components/VoiceLiveBar';
import {
  Activity,
  AlertCircle,
  ArrowRight,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Compass,
  Download,
  FilePlus2,
  FileSearch,
  FlaskConical,
  HelpCircle,
  ListFilter,
  PanelLeftClose,
  PanelLeftOpen,
  PanelRightClose,
  PanelRightOpen,
  Paperclip,
  Pause,
  Play,
  RefreshCw,
  Send,
  ShieldCheck,
  Sparkles,
  Square,
  X,
} from 'lucide-react';

const MAX_ATTACHMENTS = 5;
const MAX_FILE_BYTES = 2 * 1024 * 1024; // 2 MB
const MAX_TOTAL_BYTES = 10 * 1024 * 1024; // 10 MB

interface ChatThreadEntry {
  id: string;
  role: 'user' | 'assistant' | 'system';
  text: string;
  ts: string;
  utteranceId?: string;
  turnId?: string;
  streaming?: boolean;
  interrupted?: boolean;
  verificationLevel?: string | null;
  artifacts?: TypedArtifact[];
  modality?: 'text' | 'voice';
  measurements?: TurnMeasurements;
}

interface WorkspaceScreenProps {
  session: DemoSessionInfo | null;
  sessionState?: SessionLifecycleState;
  sharedIncidents?: IncidentRecord[];
  sharedIncidentsLoading?: boolean;
  onRefreshIncidents?: () => Promise<void> | void;
  selectedIncidentId: string | null;
  workspaceFocusTick?: number;
  voiceStatusInfo: VoiceLiveStatusInfo | null;
  defaultTargetRepo?: string;
  defaultJiraProject?: string;
  onSelectIncident: (id: string | null) => void;
  onNavigateSandbox: () => void;
  onNavigateIncidents: () => void;
  onOpenAuditDrawer: (incidentId?: string) => void;
  onOpenSessionModal: () => void;
  onRefreshSession?: () => Promise<void> | void;
  onVoiceStateChange: (state: VoiceState, nativeLive: boolean) => void;
}

const ACTIVITY_EVENT_TYPES = new Set([
  'turn_started',
  'turn_paused',
  'turn_resumed',
  'turn_cancelled',
  'route_selected',
  'specialist_started',
  'tool_started',
  'tool_completed',
  'tool_failed',
  'evidence_verified',
  'evidence_rejected',
  'independent_verification',
  'investigation_redirected',
  'report_ready',
  'proposal_ready',
  'action_executing',
  'effect_verified',
  'regression_completed',
]);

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
    if (['evidence_card', 'log_excerpt', 'code_diff', 'runbook'].includes(art.kind)) {
      const d = art.data || {};
      if (d.card && typeof d.card === 'object') {
        cards.push(d.card as EvidenceCard);
      } else {
        const inferredSource =
          d.source_type ||
          (art.kind === 'code_diff' ? 'code' : art.kind === 'runbook' ? 'doc' : 'log');
        cards.push({
          card_id: String(d.card_id || art.artifact_id),
          specialist: String(d.specialist || 'Verifier'),
          source_type: inferredSource as EvidenceCard['source_type'],
          pointer:
            (d.pointer as Record<string, any>) || {
              source_id: art.provenance_key || art.artifact_id,
              ...(d.path ? { path: d.path } : {}),
              ...(d.file_path ? { path: d.file_path } : {}),
            },
          snippet: String(d.snippet || d.excerpt || d.diff || d.content || art.summary || ''),
          claim: String(d.claim || art.title),
          stance: (d.stance as EvidenceCard['stance']) || 'supports',
          observed_at: String(d.observed_at || art.created_at),
          verification: {
            status: d.status === 'dropped' ? 'dropped' : 'verified',
            reason: String(d.reason || art.summary),
            evidence_level: (d.evidence_level || art.verification_level || 'SOURCE_VALIDATED') as any,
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
      ? artifacts
          .slice(0, 10)
          .map(
            (a) =>
              `- [${a.verification_level || 'recorded'}] **${a.title}** (${a.kind}): ${a.summary}`
          )
      : ['- No verified artifacts recorded yet.']),
    '',
    '## Confirmed External Receipts',
    ...(verifiedReceipts.length > 0
      ? verifiedReceipts.map(
          (r) =>
            `- ${r.provider} \`${r.external_id}\` (${r.verified_via_get ? 'GET verified' : r.status}) — ${r.external_url}`
        )
      : ['- No external write receipts committed.']),
    '',
    '## Proposed (Unconfirmed) Actions',
    ...(pendingProps.length > 0
      ? pendingProps.map(
          (p) =>
            `- [${p.status}] ${p.proposal_id} (${p.challenge_id}): ${p.action_kind} — expires ${p.expires_at}`
        )
      : ['- None pending.']),
    '',
    '## Regression Verification',
    ...(verifications.length > 0
      ? verifications.map(
          (v) =>
            `- ${v.passed ? 'PASSED' : 'FAILED'} on ${v.runtime_sha} (${v.pytest_summary}) — trace ${v.trace_id}`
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

function formatActivityLabel(evt: CanonicalEventEnvelope): string {
  const p = evt.payload || {};
  switch (evt.type) {
    case 'route_selected':
      return `Route: ${String(p.route || 'routine')}${p.model ? ` (${String(p.model)})` : ''}`;
    case 'specialist_started':
      return `Specialist: ${String(p.specialist || p.agent || 'worker')}`;
    case 'tool_started':
      return `Tool started: ${String(p.tool_name || p.tool || 'read')}`;
    case 'tool_completed':
      return `Tool completed: ${String(p.tool_name || p.tool || 'read')}`;
    case 'tool_failed':
      return `Tool failed: ${String(p.tool_name || p.tool || 'read')}`;
    case 'evidence_verified':
      return `Evidence verified`;
    case 'evidence_rejected':
      return `Evidence rejected`;
    case 'independent_verification':
      return `Independent verification: ${String(p.status || 'done')}`;
    case 'investigation_redirected':
      return `Investigation steered by operator`;
    case 'turn_paused':
      return `Investigation paused`;
    case 'turn_resumed':
      return `Investigation resumed`;
    case 'turn_cancelled':
      return String(p.reason || '') === 'stopped_by_operator'
        ? 'Investigation stopped'
        : 'Prior turn superseded';
    case 'error':
      return p.message
        ? `Investigation failed: ${String(p.message).slice(0, 80)}`
        : 'Investigation failed';
    case 'report_ready':
      return `Report ready`;
    case 'proposal_ready':
      return `Proposal drafted`;
    case 'action_executing':
      return `Executing approved action`;
    case 'effect_verified':
      return `External receipt verified`;
    case 'regression_completed':
      return `Regression check completed`;
    default:
      return evt.type;
  }
}

export const WorkspaceScreen: React.FC<WorkspaceScreenProps> = ({
  session,
  sessionState = 'active',
  sharedIncidents = [],
  sharedIncidentsLoading = false,
  onRefreshIncidents,
  selectedIncidentId,
  workspaceFocusTick = 0,
  voiceStatusInfo,
  defaultTargetRepo = 'mahesh-mettireddy/causecall',
  defaultJiraProject = 'CAUSE',
  onSelectIncident,
  onNavigateSandbox,
  onNavigateIncidents,
  onOpenAuditDrawer,
  onOpenSessionModal,
  onRefreshSession,
  onVoiceStateChange,
}) => {
  const recentIncidents = sharedIncidents;
  const loadingList = sharedIncidentsLoading;
  const [incident, setIncident] = useState<IncidentRecord | null>(null);
  const [artifacts, setArtifacts] = useState<TypedArtifact[]>([]);
  const [events, setEvents] = useState<CanonicalEventEnvelope[]>([]);
  const [proposals, setProposals] = useState<ProposalRecord[]>([]);
  const [operations, setOperations] = useState<OperationRecord[]>([]);
  const [verifications, setVerifications] = useState<SandboxRegressionResult[]>([]);
  const [rawEvidence, setRawEvidence] = useState<Array<Record<string, any>>>([]);
  const [reportTrust, setReportTrust] = useState<TrustSummary | undefined>(undefined);
  const [routingDecision, setRoutingDecision] = useState<RoutingDecision | null>(null);
  const [independentVerification, setIndependentVerification] =
    useState<IndependentVerificationSummary | null>(null);
  const [verificationExpanded, setVerificationExpanded] = useState(false);
  const [latestMeasurements, setLatestMeasurements] = useState<TurnMeasurements | null>(null);

  const [thread, setThread] = useState<ChatThreadEntry[]>([]);
  const [composerText, setComposerText] = useState('');
  const [steeringMode, setSteeringMode] = useState<'ask' | 'guide' | 'redirect'>('ask');
  const [selectedContextArtifactId, setSelectedContextArtifactId] = useState<string>('');
  const [sendingTurn, setSendingTurn] = useState(false);
  const [reconcilingTurn, setReconcilingTurn] = useState(false);
  const [paused, setPaused] = useState(false);
  const [steeringBusy, setSteeringBusy] = useState(false);
  const [launchingScenario, setLaunchingScenario] = useState<'A' | 'B' | 'C' | null>(null);
  const [turnError, setTurnError] = useState<string | null>(null);
  const [exportingReport, setExportingReport] = useState(false);
  const [reportNotice, setReportNotice] = useState<string | null>(null);

  // Attachments state (max 5 files, 2MB/file, 10MB total)
  const [attachments, setAttachments] = useState<UploadedAttachment[]>([]);
  const [uploadingFile, setUploadingFile] = useState(false);
  const [attachmentError, setAttachmentError] = useState<string | null>(null);

  // Scenario C ("Bring your own issue") custom sanitized creator
  const [showCustomCreator, setShowCustomCreator] = useState(false);
  const [customTitle, setCustomTitle] = useState('');
  const [customDescription, setCustomDescription] = useState('');
  const [customSeverity, setCustomSeverity] = useState<'P1' | 'P2' | 'P3' | 'P4'>('P2');
  const [customTraceId, setCustomTraceId] = useState('');

  // Progressive disclosure: collapsed by default on landing
  const [desktopRailOpen, setDesktopRailOpen] = useState(false);
  const [desktopInspectorOpen, setDesktopInspectorOpen] = useState(false);
  const [mobileRailOpen, setMobileRailOpen] = useState(false);
  const [mobileInspectorOpen, setMobileInspectorOpen] = useState(false);
  const [inspectorTab, setInspectorTab] = useState<'evidence' | 'trace' | 'receipts'>('evidence');
  const [inspectedCard, setInspectedCard] = useState<EvidenceCard | null>(null);
  const [voiceFeedback, setVoiceFeedback] = useState<{
    accepted: boolean;
    intent: string;
    reason: string;
    transcript: string;
  } | null>(null);
  const [handoverCopied, setHandoverCopied] = useState(false);
  const [draftingProposal, setDraftingProposal] = useState(false);
  const [dockActionBusy, setDockActionBusy] = useState(false);
  const [dockActionError, setDockActionError] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const [languageHint, setLanguageHint] = useState(() => {
    try {
      return window.sessionStorage.getItem('causecall_voice_lang') || '';
    } catch {
      return '';
    }
  });
  const handleLanguageHintChange = useCallback((lang: string) => {
    setLanguageHint(lang);
    try {
      window.sessionStorage.setItem('causecall_voice_lang', lang);
    } catch {
      // ignore storage errors
    }
  }, []);

  const turnAbortRef = useRef<AbortController | null>(null);
  const supersededAbortRef = useRef(false);
  const userStoppedRef = useRef(false);
  const activeIncidentIdRef = useRef<string | null>(selectedIncidentId);
  const latestIncidentRevRef = useRef<{ id: string; rev: number }>({ id: '', rev: 0 });
  const scrollContainerRef = useRef<HTMLDivElement>(null);
  const approvalSectionRef = useRef<HTMLDivElement>(null);
  const isNearBottomRef = useRef(true);
  const [hasNewBelow, setHasNewBelow] = useState(false);
  const [activeVoiceTool, setActiveVoiceTool] = useState<{
    name: string;
    callId?: string;
    status: 'running' | 'completed' | 'failed';
  } | null>(null);
  const threadEndRef = useRef<HTMLDivElement>(null);
  const composerInputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const isReviewer = session?.role === 'reviewer';
  const canMutate =
    sessionState !== 'expired' &&
    sessionState !== 'quota_exhausted' &&
    (session?.role === 'reviewer' || session?.role === 'visitor');

  const loadRecentIncidents = useCallback(async () => {
    try {
      await onRefreshIncidents?.();
    } catch {
      // Non-blocking refresh; IncidentsScreen handles explicit fetch errors
    }
  }, [onRefreshIncidents]);

  const loadIncidentBundle = useCallback(async (id: string, opts?: { force?: boolean }): Promise<IncidentRecord | null> => {
    try {
      const detail = await getIncidentDetail(id);
      if (activeIncidentIdRef.current !== id) {
        return null;
      }
      if (
        !opts?.force &&
        latestIncidentRevRef.current.id === id &&
        detail.incident.revision < latestIncidentRevRef.current.rev
      ) {
        return null;
      }
      latestIncidentRevRef.current = { id, rev: detail.incident.revision };
      setIncident(detail.incident);
      setArtifacts(detail.artifacts || []);
      setEvents((prev) => {
        const incoming = detail.events || [];
        if (incoming.length === 0) {
          return prev.length > 0 && prev[0]?.incident_id === id ? prev : [];
        }
        const maxIncomingSeq = incoming.reduce((mx, e) => Math.max(mx, e.seq || 0), 0);
        const tailLive = prev.filter((e) => e.incident_id === id && (e.seq || 0) > maxIncomingSeq);
        return tailLive.length > 0 ? [...incoming, ...tailLive] : incoming;
      });
      setProposals(detail.proposals || []);
      setOperations(detail.operations || []);
      setVerifications(detail.verifications || []);
      setRawEvidence(detail.evidence || []);
      setReportTrust(detail.report?.trust);
      if (detail.incident.status !== 'INVESTIGATING' && detail.incident.status !== 'VERIFYING') {
        setReconcilingTurn(false);
        setActiveVoiceTool((prev) => (prev?.name === 'investigate_incident' ? null : prev));
        if (detail.incident.status === 'FAILED' && !turnAbortRef.current) {
          const errEvts = (detail.events || []).filter((e) => e.type === 'error');
          const lastErr = errEvts[errEvts.length - 1];
          const errMsg = lastErr?.payload?.message ? String(lastErr.payload.message) : null;
          setTurnError(errMsg || 'Investigation failed on server. Review trace or retry.');
        } else {
          setTurnError((prev) =>
            prev && (prev.includes('taking longer than expected') || prev.includes('still running on server'))
              ? null
              : prev
          );
        }
      }

      const rebuiltThread: ChatThreadEntry[] = [];
      let latestIndep: IndependentVerificationSummary | null = null;
      let latestRoute: RoutingDecision | null = null;
      const seenKeys = new Set<string>();

      for (const evt of detail.events || []) {
        if (evt.type === 'turn_started' && evt.payload?.message && evt.payload?.modality !== 'voice') {
          const text = String(evt.payload.message).trim();
          const turnKey = `user:${String(evt.payload.turn_id || evt.event_id)}`;
          if (text && !seenKeys.has(turnKey)) {
            seenKeys.add(turnKey);
            rebuiltThread.push({
              id: `turn-user-${evt.event_id}`,
              role: 'user',
              text,
              ts: evt.ts,
              turnId: evt.payload.turn_id ? String(evt.payload.turn_id) : undefined,
              modality: evt.payload.modality === 'voice' ? 'voice' : 'text',
            });
          }
        } else if (evt.type === 'transcript_final' && evt.payload?.text) {
          const role = evt.payload.role === 'user' ? 'user' : 'assistant';
          const text = String(evt.payload.text);
          const uttId = evt.payload.utterance_id ? String(evt.payload.utterance_id) : undefined;
          const turnKey = uttId
            ? `utt:${uttId}`
            : `${role}:${String(evt.payload.turn_id || evt.event_id)}`;
          if (seenKeys.has(turnKey)) continue;
          seenKeys.add(turnKey);
          rebuiltThread.push({
            id: uttId || evt.event_id,
            role,
            text,
            ts: evt.ts,
            utteranceId: uttId,
            turnId: evt.payload.turn_id ? String(evt.payload.turn_id) : undefined,
            streaming: false,
            interrupted: Boolean(evt.payload.interrupted),
            modality: evt.payload.modality === 'voice' ? 'voice' : 'text',
          });
        } else if (evt.type === 'report_ready' && evt.payload?.summary) {
          const text = String(evt.payload.summary);
          const turnKey = `assistant:${String(evt.payload.turn_id || evt.event_id)}`;
          if (seenKeys.has(turnKey)) continue;
          seenKeys.add(turnKey);
          rebuiltThread.push({
            id: evt.event_id,
            role: 'assistant',
            text,
            ts: evt.ts,
            verificationLevel: String(evt.payload.policy_action || 'verified'),
          });
        } else if (evt.type === 'independent_verification' && evt.payload) {
          latestIndep = evt.payload as unknown as IndependentVerificationSummary;
        } else if (evt.type === 'route_selected' && evt.payload) {
          latestRoute = evt.payload as unknown as RoutingDecision;
        }
      }
      if (latestIndep) setIndependentVerification(latestIndep);
      if (latestRoute) setRoutingDecision(latestRoute);
      setThread((prev) => {
        const unpersisted = prev.filter((entry) => {
          if (entry.utteranceId && seenKeys.has(`utt:${entry.utteranceId}`)) return false;
          if (entry.turnId && seenKeys.has(`${entry.role}:${entry.turnId}`)) return false;
          return !rebuiltThread.some(
            (r) =>
              (entry.utteranceId && r.utteranceId === entry.utteranceId) ||
              (r.role === entry.role && r.text.trim() === entry.text.trim())
          );
        });
        return [...rebuiltThread, ...unpersisted];
      });
      if (detail.incident.verified_report_ref || (detail.artifacts || []).length > 0) {
        setSteeringMode((prev) => (prev === 'redirect' ? 'redirect' : 'ask'));
      } else {
        setSteeringMode('guide');
      }
      return detail.incident;
    } catch (err) {
      if (err instanceof CauseCallApiError && err.status === 404) {
        setTurnError(`Incident ${id} is not accessible in your current session.`);
        onSelectIncident(null);
        return null;
      }
      setTurnError(err instanceof Error ? err.message : 'Unable to load incident details');
      return null;
    }
  }, [onSelectIncident]);

  useEffect(() => {
    activeIncidentIdRef.current = selectedIncidentId;
    if (!selectedIncidentId) {
      latestIncidentRevRef.current = { id: '', rev: 0 };
      setIncident(null);
      setArtifacts([]);
      setEvents([]);
      setProposals([]);
      setOperations([]);
      setVerifications([]);
      setRawEvidence([]);
      setReportTrust(undefined);
      setRoutingDecision(null);
      setIndependentVerification(null);
      setLatestMeasurements(null);
      setThread([]);
      setSteeringMode('guide');
      setPaused(false);
      setVoiceFeedback(null);
      setTurnError(null);
      setDockActionError(null);
      setSelectedContextArtifactId('');
      setActiveVoiceTool(null);
      return;
    }
    if (latestIncidentRevRef.current.id !== selectedIncidentId) {
      latestIncidentRevRef.current = { id: selectedIncidentId, rev: 0 };
      setIncident(null);
      setArtifacts([]);
      setEvents([]);
      setProposals([]);
      setOperations([]);
      setVerifications([]);
      setRawEvidence([]);
      setReportTrust(undefined);
      setRoutingDecision(null);
      setIndependentVerification(null);
      setLatestMeasurements(null);
      setThread([]);
      setPaused(false);
      setVoiceFeedback(null);
      setTurnError(null);
      setDockActionError(null);
      setSelectedContextArtifactId('');
      setActiveVoiceTool(null);
    }
    loadIncidentBundle(selectedIncidentId, { force: true });

    const unsubscribe = subscribeIncidentEvents(
      selectedIncidentId,
      (evt) => {
        setEvents((prev) => {
          if (
            prev.some(
              (e) => e.event_id === evt.event_id || (e.seq > 0 && e.seq === evt.seq)
            )
          ) {
            return prev;
          }
          return [...prev, evt];
        });
        if (evt.type === 'route_selected' && evt.payload) {
          setRoutingDecision(evt.payload as unknown as RoutingDecision);
        }
        if (evt.type === 'independent_verification' && evt.payload) {
          setIndependentVerification(evt.payload as unknown as IndependentVerificationSummary);
        }
        if (evt.type === 'turn_paused') {
          setPaused(true);
        }
        if (evt.type === 'turn_resumed') {
          setPaused(false);
        }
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
            'turn_cancelled',
            'error',
            'turn_paused',
            'turn_resumed',
            'transcript_final',
          ].includes(evt.type)
        ) {
          loadIncidentBundle(selectedIncidentId);
          void loadRecentIncidents();
        }
      },
      undefined,
      0
    );

    return () => unsubscribe();
  }, [selectedIncidentId, workspaceFocusTick, loadIncidentBundle, loadRecentIncidents]);

  // Continuous bounded status reconciliation while server reports a non-terminal active turn
  useEffect(() => {
    if (!incident || paused || (incident.status !== 'INVESTIGATING' && incident.status !== 'VERIFYING')) {
      return;
    }
    let cancelled = false;
    let polls = 0;
    const MAX_SYNC_POLLS = 80; // Bounded ~4m window at 3s cadence
    let timerId: number | undefined;

    const tick = async () => {
      if (cancelled) return;
      polls += 1;
      const updated = await loadIncidentBundle(incident.incident_id, { force: true });
      if (cancelled) return;
      if (updated && updated.status !== 'INVESTIGATING' && updated.status !== 'VERIFYING') {
        setReconcilingTurn(false);
        await loadRecentIncidents();
        await onRefreshSession?.();
        return;
      }
      if (polls >= MAX_SYNC_POLLS) {
        setReconcilingTurn(false);
        setTurnError(
          'Investigation status sync timed out while waiting for completion. Refresh or send a follow-up to inspect latest state.'
        );
        return;
      }
      timerId = window.setTimeout(tick, 3000);
    };

    timerId = window.setTimeout(tick, 3000);
    return () => {
      cancelled = true;
      if (timerId !== undefined) window.clearTimeout(timerId);
    };
  }, [incident?.incident_id, incident?.status, paused, loadIncidentBundle, loadRecentIncidents, onRefreshSession]);

  useEffect(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    if (isNearBottomRef.current) {
      window.requestAnimationFrame(() => {
        if (scrollContainerRef.current) {
          scrollContainerRef.current.scrollTop = scrollContainerRef.current.scrollHeight;
        }
      });
      setHasNewBelow(false);
    } else if (thread.length > 0) {
      setHasNewBelow(true);
    }
  }, [thread]);

  const handleMainScroll = useCallback(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    const dist = el.scrollHeight - el.scrollTop - el.clientHeight;
    const near = dist <= 96;
    isNearBottomRef.current = near;
    if (near) {
      setHasNewBelow(false);
    }
  }, []);

  const jumpToLatest = useCallback(() => {
    const el = scrollContainerRef.current;
    if (!el) return;
    isNearBottomRef.current = true;
    setHasNewBelow(false);
    el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  }, []);

  const handleVoiceTranscriptEvent = useCallback((evt: VoiceTranscriptEvent) => {
    const text = (evt.text || '').trim();
    if (!text) return;
    const isFinal = evt.type === 'transcript_final';
    const uttId = evt.utterance_id;
    const entryId = uttId || `voice-live-${evt.role}`;
    setThread((prev) => {
      const idx = prev.findIndex(
        (m) => (uttId && m.utteranceId === uttId) || m.id === entryId
      );
      if (idx >= 0) {
        const updated = [...prev];
        updated[idx] = {
          ...updated[idx],
          id: entryId,
          utteranceId: uttId || updated[idx].utteranceId,
          turnId: evt.turn_id || updated[idx].turnId,
          text,
          streaming: !isFinal,
          interrupted: Boolean(evt.interrupted),
          ts: evt.ts || updated[idx].ts,
        };
        return updated;
      }
      return [
        ...prev,
        {
          id: entryId,
          utteranceId: uttId,
          turnId: evt.turn_id,
          role: evt.role,
          text,
          ts: evt.ts || new Date().toISOString(),
          modality: 'voice',
          streaming: !isFinal,
          interrupted: Boolean(evt.interrupted),
        },
      ];
    });
  }, []);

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

  const liveActivityFeed = useMemo(
    () => events.filter((e) => ACTIVITY_EVENT_TYPES.has(e.type)).slice(-8),
    [events]
  );

  const totalAttachmentBytes = useMemo(
    () => attachments.reduce((sum, a) => sum + (a.size_bytes || 0), 0),
    [attachments]
  );

  const handleFilesSelected = async (fileList: FileList | null) => {
    if (!fileList || fileList.length === 0) return;
    setAttachmentError(null);

    const incoming = Array.from(fileList);
    if (attachments.length + incoming.length > MAX_ATTACHMENTS) {
      setAttachmentError(`Maximum ${MAX_ATTACHMENTS} files allowed per investigation.`);
      return;
    }

    let runningBytes = totalAttachmentBytes;
    for (const file of incoming) {
      if (file.size > MAX_FILE_BYTES) {
        setAttachmentError(`"${file.name}" exceeds the 2 MB per-file limit.`);
        return;
      }
      runningBytes += file.size;
      if (runningBytes > MAX_TOTAL_BYTES) {
        setAttachmentError('Total attachments exceed the 10 MB limit.');
        return;
      }
    }

    setUploadingFile(true);
    try {
      const uploaded: UploadedAttachment[] = [];
      for (const file of incoming) {
        const res = await uploadIngestFile(file);
        uploaded.push({ ...res, file });
      }
      if (incident) {
        await attachFilesToIncident(incident.incident_id, uploaded);
      }
      setAttachments((prev) => [...prev, ...uploaded]);
      await onRefreshSession?.();
    } catch (err) {
      setAttachmentError(err instanceof Error ? err.message : 'File upload failed');
    } finally {
      setUploadingFile(false);
      if (fileInputRef.current) fileInputRef.current.value = '';
    }
  };

  const removeAttachment = (attachmentId: string) => {
    setAttachments((prev) => prev.filter((a) => a.attachment_id !== attachmentId));
    setAttachmentError(null);
  };

  const executeTurnOnIncident = async (
    targetIncident: IncidentRecord,
    messageText: string,
    steeringAction: SteeringAction,
    attachedList: UploadedAttachment[]
  ) => {
    setTurnError(null);
    setSendingTurn(true);
    setReconcilingTurn(false);
    setPaused(false);
    userStoppedRef.current = false;

    const optimisticUser: ChatThreadEntry = {
      id: `local-${Date.now()}`,
      role: 'user',
      text: messageText,
      ts: new Date().toISOString(),
      modality: 'text',
    };
    setThread((prev) => [...prev, optimisticUser]);

    if (turnAbortRef.current) {
      supersededAbortRef.current = true;
      turnAbortRef.current.abort();
    } else {
      supersededAbortRef.current = false;
    }
    const abortCtrl = new AbortController();
    turnAbortRef.current = abortCtrl;
    const isAsk = steeringAction === 'ask';

    try {
      const resolvedAttachmentIds = attachedList.some((a) => Boolean(a.file))
        ? (
            await attachFilesToIncident(
              targetIncident.incident_id,
              attachedList,
              abortCtrl.signal
            )
          ).attachment_ids
        : attachedList.map((a) => a.attachment_id);
      const resp = await submitIncidentTurn(
        targetIncident.incident_id,
        {
          message: messageText,
          selected_artifact_id: selectedContextArtifactId || undefined,
          expected_revision: isAsk ? undefined : latestIncidentRevRef.current.rev || targetIncident.revision,
          client_request_id:
            typeof crypto !== 'undefined' && crypto.randomUUID
              ? crypto.randomUUID()
              : `turn-${Date.now()}`,
          modality: 'text',
          language_hint: languageHint || undefined,
          steering_action: steeringAction,
          read_only: isAsk,
          attachment_ids: resolvedAttachmentIds,
        },
        abortCtrl.signal
      );

      if (resp.routing) setRoutingDecision(resp.routing);
      if (resp.independent_verification) {
        setIndependentVerification(resp.independent_verification);
      }
      if (resp.measurements && Object.keys(resp.measurements).length > 0) {
        setLatestMeasurements(resp.measurements);
      }

      setAttachments([]);
      await loadIncidentBundle(targetIncident.incident_id, { force: true });
      // Ensure assistant reply is visible if server bundle events did not yet emit it
      setThread((prev) => {
        if (prev.some((m) => m.role === 'assistant' && m.text === resp.assistant_message)) {
          return prev;
        }
        return [
          ...prev,
          {
            id: resp.turn_id,
            role: 'assistant',
            text: resp.assistant_message,
            ts: new Date().toISOString(),
            verificationLevel: resp.abstention_reason ? 'abstain' : 'verified',
            artifacts: resp.artifacts,
            modality: 'text',
            measurements: resp.measurements,
          },
        ];
      });
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      const isTimeoutOrAbort =
        (err instanceof DOMException && (err.name === 'AbortError' || err.name === 'TimeoutError')) ||
        (err instanceof CauseCallApiError && err.status === 408);
      if (isTimeoutOrAbort) {
        if (userStoppedRef.current) {
          setTurnError('Investigation stopped by operator.');
        } else if (supersededAbortRef.current && turnAbortRef.current !== abortCtrl) {
          supersededAbortRef.current = false;
          return;
        } else {
          // Request timed out on client while backend may still be completing fallback/verification
          setReconcilingTurn(true);
          setTurnError(
            'Investigation is still running on server; syncing live server status…'
          );
          const synced = await loadIncidentBundle(targetIncident.incident_id, { force: true });
          if (synced && synced.status !== 'INVESTIGATING' && synced.status !== 'VERIFYING') {
            setReconcilingTurn(false);
            if (synced.status !== 'FAILED') {
              setTurnError(null);
            }
          }
          await loadRecentIncidents();
          await onRefreshSession?.();
        }
        return;
      }
      if (err instanceof CauseCallApiError && err.status === 409) {
        await loadIncidentBundle(targetIncident.incident_id, { force: true });
        setTurnError(
          'Incident advanced to a newer revision on the server; synced latest state. Review and retry if needed.'
        );
        return;
      }
      setTurnError(err instanceof Error ? err.message : 'Failed to process investigation turn');
    } finally {
      if (turnAbortRef.current === abortCtrl) {
        turnAbortRef.current = null;
      }
      setSendingTurn(false);
    }
  };

  const handleUnifiedSubmit = async (overrideText?: string) => {
    const rawText = (overrideText ?? composerText).trim();
    if (!rawText || sendingTurn || launchingScenario !== null) return;
    if (!canMutate) {
      setTurnError(
        'Guest read-only sessions cannot run new investigation turns. Switch to an Active session.'
      );
      return;
    }

    if (!overrideText) setComposerText('');

    if (incident) {
      await executeTurnOnIncident(incident, rawText, steeringMode, attachments);
      return;
    }

    // No active incident yet -> create sanitized custom incident from Workspace prompt
    if (rawText.length < 3) {
      setTurnError('Please describe the outage symptom in at least 3 characters.');
      return;
    }
    setTurnError(null);
    setLaunchingScenario('C');
    try {
      const rawDesc =
        attachments.length > 0
          ? `${rawText}\n\nAttached evidence files: ${attachments.map((a) => a.filename).join(', ')}`
          : rawText;
      const created = await createIncident({
        title: rawText.slice(0, 120),
        description: rawDesc.slice(0, 2000),
        severity: 'P2',
      });
      activeIncidentIdRef.current = created.incident_id;
      latestIncidentRevRef.current = { id: created.incident_id, rev: created.revision };
      setIncident(created);
      onSelectIncident(created.incident_id);
      await executeTurnOnIncident(created, rawText, 'guide', attachments);
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Unable to start investigation');
    } finally {
      setLaunchingScenario(null);
    }
  };

  const handleLaunchScenario = async (scenario: 'A' | 'B') => {
    if (!canMutate) {
      setTurnError('Guest read-only sessions cannot trigger live scenarios. Switch to Active session.');
      return;
    }
    setTurnError(null);
    setLaunchingScenario(scenario);
    try {
      const tx = await executeSandboxTransaction(
        scenario === 'A'
          ? {
              amount_minor: 4500000,
              transfer_type: 'same_day',
              tier: 'standard',
              clock_case: 'early_morning_ist',
            }
          : {
              amount_minor: 10000000,
              transfer_type: 'same_day',
              tier: 'standard',
              clock_case: 'midday_ist',
            }
      );
      if (!tx.incident_id) {
        setTurnError('Scenario executed without generating an incident.');
        return;
      }
      const detail = await getIncidentDetail(tx.incident_id);
      activeIncidentIdRef.current = detail.incident.incident_id;
      latestIncidentRevRef.current = { id: detail.incident.incident_id, rev: detail.incident.revision };
      setIncident(detail.incident);
      onSelectIncident(tx.incident_id);
      const neutralPrompt =
        scenario === 'A'
          ? 'Why was this ₹45,000 same-day transfer at 00:30 IST rejected? Inspect logs, telemetry, and policy docs.'
          : 'Why did this ₹1,00,000 daytime transfer fail or calculate an unexpected fee? Inspect logs, telemetry, and policy docs.';
      await executeTurnOnIncident(detail.incident, neutralPrompt, 'guide', attachments);
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Failed to start scenario');
    } finally {
      setLaunchingScenario(null);
    }
  };

  const handleCreateCustomIncident = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!canMutate) {
      setTurnError('Guest read-only sessions cannot create incidents.');
      return;
    }
    const title = customTitle.trim();
    const desc = customDescription.trim();
    if (title.length < 3 || desc.length < 3) {
      setTurnError('Please provide both a short symptom title and description (at least 3 characters).');
      return;
    }
    setTurnError(null);
    setLaunchingScenario('C');
    try {
      const created = await createIncident({
        title,
        description: desc,
        severity: customSeverity,
        trace_id: customTraceId.trim() || undefined,
      });
      setShowCustomCreator(false);
      setCustomTitle('');
      setCustomDescription('');
      setCustomTraceId('');
      activeIncidentIdRef.current = created.incident_id;
      latestIncidentRevRef.current = { id: created.incident_id, rev: created.revision };
      setIncident(created);
      onSelectIncident(created.incident_id);
      await executeTurnOnIncident(
        created,
        `Investigate reported symptom: ${title}. Details: ${desc}`,
        'guide',
        attachments
      );
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Failed to create custom incident');
    } finally {
      setLaunchingScenario(null);
    }
  };

  const handlePause = async () => {
    if (!incident || steeringBusy) return;
    setSteeringBusy(true);
    setTurnError(null);
    try {
      await pauseIncident(incident.incident_id);
      setPaused(true);
      await loadIncidentBundle(incident.incident_id);
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Pause failed');
    } finally {
      setSteeringBusy(false);
    }
  };

  const handleResume = async () => {
    if (!incident || steeringBusy) return;
    setSteeringBusy(true);
    setSendingTurn(true);
    setReconcilingTurn(false);
    setTurnError(null);
    const abortCtrl = new AbortController();
    turnAbortRef.current = abortCtrl;
    try {
      await resumeIncident(incident.incident_id, abortCtrl.signal);
      setPaused(false);
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      const isTimeout =
        (err instanceof DOMException && (err.name === 'TimeoutError' || err.name === 'AbortError')) ||
        (err instanceof CauseCallApiError && err.status === 408);
      if (isTimeout) {
        setPaused(false);
        setReconcilingTurn(true);
        setTurnError('Resumed investigation is still running on server; syncing live server status…');
        const synced = await loadIncidentBundle(incident.incident_id, { force: true });
        if (synced && synced.status !== 'INVESTIGATING' && synced.status !== 'VERIFYING') {
          setReconcilingTurn(false);
          if (synced.status !== 'FAILED') setTurnError(null);
        }
        await loadRecentIncidents();
        await onRefreshSession?.();
      } else {
        setTurnError(err instanceof Error ? err.message : 'Resume failed');
      }
    } finally {
      if (turnAbortRef.current === abortCtrl) turnAbortRef.current = null;
      setSendingTurn(false);
      setSteeringBusy(false);
    }
  };

  const handleStop = async () => {
    userStoppedRef.current = true;
    turnAbortRef.current?.abort();
    setSendingTurn(false);
    if (!incident) return;
    setSteeringBusy(true);
    try {
      await stopIncident(incident.incident_id);
      setPaused(false);
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
    } catch (err) {
      if (!(err instanceof CauseCallApiError && err.status === 404)) {
        setTurnError(err instanceof Error ? err.message : 'Stop request failed');
      }
    } finally {
      setSteeringBusy(false);
    }
  };

  const handleDraftProposal = async () => {
    if (!incident || draftingProposal) return;
    setDraftingProposal(true);
    setTurnError(null);
    setDockActionError(null);
    try {
      const targetRev = latestIncidentRevRef.current.id === incident.incident_id
        ? latestIncidentRevRef.current.rev
        : incident.revision;
      await createProposal(incident.incident_id, {
        action_kind: isReviewer ? 'composite_remediation' : 'stage_fixed_artifact',
        severity: incident.severity,
        assignee: incident.owner_assignee || 'oncall-sre',
        owner_team: incident.owner_team || 'team-payments',
        title: `Remediate ${incident.title}`.slice(0, 180),
        description: isReviewer
          ? `Create GitHub issue, Jira ticket, remediation PR, and stage fixed artifact for ${incident.incident_id}.`
          : `Stage reviewed fixed sandbox artifact and run verification for ${incident.incident_id}.`,
        target_repo: defaultTargetRepo,
        target_jira_project: defaultJiraProject,
        fixed_artifact_id: 'fixed',
        expected_incident_revision: targetRev,
      });
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      if (err instanceof CauseCallApiError && err.status === 409) {
        await loadIncidentBundle(incident.incident_id, { force: true });
        setTurnError('Incident revision changed on the server; synced latest state. Click Draft Proposal again if still needed.');
        return;
      }
      setTurnError(err instanceof Error ? err.message : 'Unable to draft proposal');
    } finally {
      setDraftingProposal(false);
    }
  };

  useEffect(() => {
    if (activeProposal?.status !== 'pending') return;
    setNowMs(Date.now());
    const id = window.setInterval(() => setNowMs(Date.now()), 5000);
    return () => window.clearInterval(id);
  }, [activeProposal?.proposal_id, activeProposal?.status]);

  const isPendingProposal = Boolean(
    activeProposal && activeProposal.status === 'pending' && Date.parse(activeProposal.expires_at) > nowMs
  );
  const hasOpenProposalOrOp = Boolean(
    isPendingProposal ||
      ['RESERVED', 'EXECUTING', 'UNKNOWN', 'PARTIAL'].includes(activeOperation?.status || '') ||
      (activeOperation?.status === 'COMPLETED' && incident?.status === 'REMEDIATION_STAGED')
  );
  const canDraftProposal = Boolean(
    incident &&
      !sendingTurn &&
      launchingScenario === null &&
      incident.verified_report_ref &&
      !['DETECTED', 'INVESTIGATING', 'NEEDS_EVIDENCE', 'RESOLVED'].includes(incident.status) &&
      !hasOpenProposalOrOp &&
      canMutate
  );

  const openInspectorTab = useCallback((tab: 'evidence' | 'trace' | 'receipts') => {
    setInspectorTab(tab);
    if (typeof window !== 'undefined' && window.innerWidth >= 1024) {
      setDesktopInspectorOpen(true);
    } else {
      setMobileInspectorOpen(true);
    }
  }, []);

  const handleDockQuickApprove = async () => {
    if (!incident || !activeProposal || dockActionBusy || !canMutate) return;
    setDockActionBusy(true);
    setDockActionError(null);
    try {
      await submitProposalDecision(activeProposal.proposal_id, {
        decision: 'approve',
        challenge_id: activeProposal.challenge_id,
        expected_incident_revision: activeProposal.incident_revision,
        expected_action_revision: activeProposal.action_revision,
        expected_hash: activeProposal.canonical_hash,
        client_request_id:
          typeof crypto !== 'undefined' && crypto.randomUUID
            ? crypto.randomUUID()
            : `dec-${Date.now()}-${Math.random().toString(16).slice(2)}`,
        confirmation_phrase: `Confirm challenge ${activeProposal.challenge_id}`,
      });
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      setDockActionError(err instanceof Error ? err.message : 'Approval request failed');
      if (err instanceof CauseCallApiError && (err.status === 409 || err.status === 408)) {
        await loadIncidentBundle(incident.incident_id, { force: true });
        await loadRecentIncidents();
      }
    } finally {
      setDockActionBusy(false);
    }
  };

  const handleDockQuickReconcile = async () => {
    if (!incident || !activeOperation || dockActionBusy || !canMutate) return;
    setDockActionBusy(true);
    setDockActionError(null);
    try {
      await reconcileOperation(activeOperation.operation_id);
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      setDockActionError(err instanceof Error ? err.message : 'Reconciliation failed');
    } finally {
      setDockActionBusy(false);
    }
  };

  const handleDockQuickVerify = async () => {
    if (!incident || !activeOperation || dockActionBusy || !canMutate) return;
    setDockActionBusy(true);
    setDockActionError(null);
    try {
      await verifyIncidentClose(incident.incident_id, {
        operation_id: activeOperation.operation_id,
        artifact_id: 'fixed',
        expected_incident_revision:
          latestIncidentRevRef.current.id === incident.incident_id
            ? latestIncidentRevRef.current.rev
            : incident.revision,
      });
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      setDockActionError(err instanceof Error ? err.message : 'Verification failed');
      await loadIncidentBundle(incident.incident_id, { force: true });
      await loadRecentIncidents();
    } finally {
      setDockActionBusy(false);
    }
  };

  const handleDownloadRedactedReport = async () => {
    if (!incident || exportingReport) return;
    setExportingReport(true);
    setReportNotice(null);
    setTurnError(null);
    try {
      const rep = await exportIncidentReport(incident.incident_id, true);
      const blob = new Blob([JSON.stringify(rep, null, 2)], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${incident.incident_id}-redacted-report.json`;
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
      setReportNotice(
        rep.gcs_export?.exported && rep.gcs_export.uri
          ? `Report downloaded and archived to private storage (${rep.gcs_export.uri}).`
          : 'Redacted JSON report downloaded.'
      );
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Failed to export redacted report');
    } finally {
      setExportingReport(false);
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
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    }
  };

  const receiptCount = useMemo(
    () => operations.reduce((sum, op) => sum + (op.receipts?.length || 0), 0),
    [operations]
  );

  const inspectorContent = (
    <div className="flex flex-col h-full bg-[var(--cc-surface)] text-[var(--cc-text)]">
      <div className="p-3 border-b border-[var(--cc-border)] flex items-center justify-between gap-2">
        <div role="tablist" aria-label="Inspector views" className="flex items-center gap-1">
          {([
            { id: 'evidence', label: `Evidence (${evidenceCards.length})` },
            { id: 'trace', label: `Trace (${events.length})` },
            { id: 'receipts', label: `Receipts (${receiptCount})` },
          ] as const).map((tab) => (
            <button
              key={tab.id}
              role="tab"
              type="button"
              aria-selected={inspectorTab === tab.id}
              onClick={() => setInspectorTab(tab.id)}
              className={`min-h-[34px] px-2.5 py-1 rounded-lg text-xs font-medium transition-colors ${
                inspectorTab === tab.id
                  ? 'bg-[var(--cc-accent)] text-white font-semibold'
                  : 'text-[var(--cc-text-muted)] hover:text-[var(--cc-text)] hover:bg-[var(--cc-surface-alt)]'
              }`}
            >
              {tab.label}
            </button>
          ))}
        </div>
        {incident && (
          <button
            type="button"
            onClick={() => onOpenAuditDrawer(incident.incident_id)}
            className="min-h-[34px] px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-accent-fg)] border border-[var(--cc-border)] text-xs font-medium"
          >
            Audit Ledger
          </button>
        )}
      </div>

      <div className="flex-1 overflow-y-auto p-3 space-y-3">
        {!incident ? (
          <div className="text-xs text-[var(--cc-text-muted)] p-4 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-center">
            Start a conversation or run a discovery scenario to inspect verified evidence, traces, and receipts.
          </div>
        ) : inspectorTab === 'evidence' ? (
          <>
            {reportTrust && <TrustMeter trust={reportTrust} />}
            {evidenceCards.length === 0 ? (
              <div className="text-xs text-[var(--cc-text-muted)] p-4 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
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
              <div className="text-xs text-[var(--cc-text-muted)] p-4 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                No external receipts recorded yet. Receipts appear only after explicit on-screen approval and GET verification.
              </div>
            ) : (
              operations
                .flatMap((op) => op.receipts || [])
                .map((rec) => (
                  <div
                    key={rec.receipt_id}
                    className="p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs space-y-1"
                  >
                    <div className="font-mono font-semibold text-[var(--cc-text)]">
                      {rec.provider} · {rec.external_id}
                    </div>
                    <div className="text-[var(--cc-text-secondary)]">
                      Status: {rec.status} · GET Verified: {String(rec.verified_via_get)}
                    </div>
                    <div className="text-[11px] font-mono text-[var(--cc-text-muted)]">
                      Observed: {rec.observed_at}
                    </div>
                  </div>
                ))
            )}
          </div>
        )}
      </div>
    </div>
  );

  const railContent = (
    <div className="flex flex-col h-full bg-[var(--cc-surface)] text-[var(--cc-text)]">
      <div className="p-3 border-b border-[var(--cc-border)] flex items-center justify-between gap-2">
        <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)]">
          Session Incidents
        </h2>
        <div className="flex items-center gap-1">
          <button
            type="button"
            onClick={loadRecentIncidents}
            aria-label="Refresh incidents"
            className="min-w-[32px] min-h-[32px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:bg-[var(--cc-surface-alt)] hover:text-[var(--cc-text)]"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loadingList ? 'animate-spin' : ''}`} aria-hidden="true" />
          </button>
        </div>
      </div>

      <div className="p-2.5 border-b border-[var(--cc-border)]">
        <button
          type="button"
          onClick={() => {
            onSelectIncident(null);
            setMobileRailOpen(false);
            window.setTimeout(() => composerInputRef.current?.focus(), 50);
          }}
          className="w-full min-h-[38px] px-3 py-1.5 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold transition-colors"
        >
          New Investigation
        </button>
      </div>

      <div className="flex-1 overflow-y-auto p-2 space-y-1.5">
        {recentIncidents.length === 0 ? (
          <div className="p-3 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text-muted)] text-center">
            No incidents in this session yet.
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
                className={`w-full text-left p-2.5 rounded-xl border transition-colors ${
                  active
                    ? 'bg-[var(--cc-accent-soft)] border-[var(--cc-accent-border)] text-[var(--cc-text)]'
                    : 'bg-[var(--cc-surface-alt)] border-[var(--cc-border)] text-[var(--cc-text-secondary)] hover:border-[var(--cc-border-strong)]'
                }`}
              >
                <div className="flex items-center justify-between gap-1 mb-1">
                  <span className="font-mono text-[11px] font-semibold text-[var(--cc-accent-fg)] truncate">
                    {item.incident_id}
                  </span>
                  <span className="text-[11px] font-mono text-[var(--cc-text-muted)]">{item.severity}</span>
                </div>
                <div className="text-xs font-medium line-clamp-2 text-[var(--cc-text)]">{item.title}</div>
                <div className="text-[11px] font-mono text-[var(--cc-text-muted)] mt-1 truncate">
                  {item.status} · rev {item.revision}
                </div>
              </button>
            );
          })
        )}
      </div>

      <div className="p-2.5 border-t border-[var(--cc-border)]">
        <button
          type="button"
          onClick={onNavigateIncidents}
          className="w-full min-h-[36px] px-3 py-1.5 rounded-xl bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)] text-xs font-medium"
        >
          View All Incidents
        </button>
      </div>
    </div>
  );

  // Genuine 6-stage state derivation (no simulated timers)
  const activeStage = useMemo(() => {
    if (sendingTurn || launchingScenario !== null || incident?.status === 'INVESTIGATING' || incident?.status === 'VERIFYING') {
      return 'in_progress';
    }
    if (isPendingProposal || (activeProposal?.status === 'approved' && incident?.status === 'REMEDIATION_STAGED')) {
      return 'proposed';
    }
    if (incident?.status === 'RESOLVED' || incident?.status === 'ROOT_CAUSE_VERIFIED' || reportTrust?.policy_action === 'CONCLUDE') {
      return 'verified_finding';
    }
    if (incident?.status === 'FAILED' || incident?.status === 'NEEDS_EVIDENCE' || reportTrust?.policy_action === 'ABSTAIN') {
      return 'insufficient';
    }
    if (reportTrust?.gate_outcome === 'SUPPORTED_HYPOTHESIS' || independentVerification?.status === 'disputed') {
      return 'suspected';
    }
    if (evidenceCards.length > 0 || artifacts.length > 0) {
      return 'evidence_discovered';
    }
    return 'detected';
  }, [sendingTurn, launchingScenario, incident?.status, reportTrust, isPendingProposal, activeProposal?.status, independentVerification?.status, evidenceCards.length, artifacts.length]);

  const composerBlock = (
    <div className="w-full space-y-2.5">
      {(turnError || attachmentError) && (
        <div
          role="alert"
          className="p-2.5 rounded-xl bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)] flex items-center gap-2"
        >
          <AlertCircle className="w-4 h-4 shrink-0" aria-hidden="true" />
          <span>{turnError || attachmentError}</span>
        </div>
      )}

      {attachments.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          {attachments.map((att) => (
            <span
              key={att.attachment_id}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)]"
            >
              <Paperclip className="w-3 h-3 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              <span className="truncate max-w-[140px]">{att.filename}</span>
              {att.pii_masked_count > 0 && (
                <span className="text-[10px] font-mono text-[var(--cc-warning-fg)]">
                  {att.pii_masked_count} PII masked
                </span>
              )}
              <button
                type="button"
                onClick={() => removeAttachment(att.attachment_id)}
                aria-label={`Remove ${att.filename}`}
                className="text-[var(--cc-text-muted)] hover:text-[var(--cc-text)]"
              >
                <X className="w-3.5 h-3.5" aria-hidden="true" />
              </button>
            </span>
          ))}
          <span className="text-[11px] font-mono text-[var(--cc-text-muted)]">
            {attachments.length}/{MAX_ATTACHMENTS} files
          </span>
        </div>
      )}

      <div className="rounded-2xl border border-[var(--cc-border-strong)] bg-[var(--cc-surface)] p-2.5 sm:p-3 shadow-[var(--cc-shadow-md)] space-y-2">
        {incident && (
          <div className="flex flex-wrap items-center gap-2 text-xs px-1 pb-1 border-b border-[var(--cc-border)]">
            <div className="inline-flex items-center gap-1">
              <Compass className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              <label htmlFor="steering-mode-select" className="text-[var(--cc-text-muted)]">
                Mode:
              </label>
              <select
                id="steering-mode-select"
                value={steeringMode}
                onChange={(e) => setSteeringMode(e.target.value as 'ask' | 'guide' | 'redirect')}
                className="min-h-[28px] px-2 py-0.5 rounded-md bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
              >
                <option value="ask">Ask / Clarify (Read-only)</option>
                <option value="guide">Guide (Re-investigate)</option>
                <option value="redirect">Redirect Hypothesis</option>
              </select>
            </div>
            {(steeringMode === 'guide' || steeringMode === 'redirect') &&
              (incident.verified_report_ref || activeProposal) && (
                <span className="text-[11px] text-[var(--cc-warning-fg)]">
                  {steeringMode === 'redirect'
                    ? 'Redirecting will invalidate pending proposals.'
                    : 'Re-investigating may update findings and revision.'}
                </span>
              )}

            {artifacts.length > 0 && (
              <div className="flex items-center gap-1.5 min-w-0">
                <label htmlFor="artifact-context-select" className="text-[var(--cc-text-muted)] shrink-0">
                  Context:
                </label>
                <select
                  id="artifact-context-select"
                  value={selectedContextArtifactId}
                  onChange={(e) => setSelectedContextArtifactId(e.target.value)}
                  className="min-h-[28px] px-2 py-0.5 rounded-md bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)] max-w-full"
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
          </div>
        )}

        <label htmlFor="workspace-composer-input" className="sr-only">
          Ask CauseCall about an incident
        </label>
        <textarea
          ref={composerInputRef}
          id="workspace-composer-input"
          rows={incident ? 2 : 3}
          value={composerText}
          onChange={(e) => setComposerText(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter' && !e.shiftKey) {
              e.preventDefault();
              handleUnifiedSubmit();
            }
          }}
          placeholder={
            sessionState === 'initializing'
              ? 'Initializing session…'
              : sessionState === 'expired'
                ? 'Session expired — start a new session above'
                : canMutate
                  ? incident
                    ? 'Ask a follow-up, steer hypothesis, or attach redacted logs…'
                    : 'Describe the outage symptom or paste sanitized error logs…'
                  : 'Read-only guest mode — switch to Active session to investigate'
          }
          className="w-full px-2 py-1 bg-transparent border-0 focus:outline-none text-sm text-[var(--cc-text)] placeholder:text-[var(--cc-text-muted)] resize-none"
        />

        <div className="flex items-center justify-between gap-2 pt-1">
          <div className="flex items-center gap-2 min-w-0">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              accept=".txt,.log,.json,.md,.csv,.pdf"
              onChange={(e) => handleFilesSelected(e.target.files)}
              className="hidden"
              aria-label="Attach sanitized files"
            />
            <button
              type="button"
              disabled={uploadingFile || attachments.length >= MAX_ATTACHMENTS || !canMutate}
              onClick={() => fileInputRef.current?.click()}
              title="Attach up to 5 files (2 MB each, 10 MB total)"
              className="min-h-[38px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)] text-xs font-medium disabled:opacity-40 shrink-0"
            >
              <Paperclip className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              <span>{uploadingFile ? 'Uploading…' : 'Attach Logs'}</span>
            </button>
            <span className="text-[11px] text-[var(--cc-text-muted)] hidden sm:inline truncate">
              Max 5 files · 2 MB each (.txt, .log, .json, .md, .csv, .pdf)
            </span>
          </div>

          {sendingTurn ? (
            <button
              type="button"
              onClick={handleStop}
              className="min-h-[38px] inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl bg-[#DC2626] hover:bg-red-700 text-white text-xs font-semibold"
            >
              <Square className="w-3.5 h-3.5" aria-hidden="true" />
              <span>Stop</span>
            </button>
          ) : (
            <button
              type="button"
              disabled={!composerText.trim() || !canMutate || launchingScenario !== null}
              onClick={() => handleUnifiedSubmit()}
              className="min-h-[38px] inline-flex items-center gap-1.5 px-4 py-1.5 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold transition-colors disabled:opacity-40"
            >
              <Send className="w-3.5 h-3.5" aria-hidden="true" />
              <span>{incident ? 'Send' : 'Investigate'}</span>
            </button>
          )}
        </div>
      </div>

      <p className="text-[11px] text-center text-[var(--cc-text-muted)]">
        Synthetic data only · Audio &amp; text PII is scrubbed; voice never executes mutations without explicit on-screen approval.
      </p>
    </div>
  );

  return (
    <div className="flex-1 flex min-h-0 h-full max-w-full overflow-hidden">
      {/* Desktop Collapsible Left Incident Rail (248px when open) */}
      {desktopRailOpen && (
        <aside aria-label="Incident list" className="hidden lg:block w-[248px] shrink-0 border-r border-[var(--cc-border)]">
          {railContent}
        </aside>
      )}

      {/* Center Conversational Workspace */}
      <section aria-label="Incident workspace" className="flex-1 min-w-0 flex flex-col bg-[var(--cc-canvas)]">
        {/* Clean Sub-header */}
        <div
          className="px-3 sm:px-5 py-2 border-b border-[var(--cc-border)] flex flex-wrap items-center justify-between gap-2"
          style={{ backgroundColor: 'var(--cc-surface-glass)' }}
        >
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <button
              type="button"
              onClick={() => setMobileRailOpen(true)}
              className="lg:hidden min-h-[36px] inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
            >
              <ListFilter className="w-3.5 h-3.5" aria-hidden="true" />
              <span>History{recentIncidents.length > 0 ? ` (${recentIncidents.length})` : ''}</span>
            </button>

            <button
              type="button"
              onClick={() => setDesktopRailOpen((v) => !v)}
              aria-label={desktopRailOpen ? 'Collapse incident history' : 'Open incident history'}
              className="hidden lg:inline-flex min-h-[34px] items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-xs font-medium text-[var(--cc-text-secondary)]"
            >
              {desktopRailOpen ? (
                <PanelLeftClose className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              ) : (
                <PanelLeftOpen className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              )}
              <span>History{recentIncidents.length > 0 ? ` (${recentIncidents.length})` : ''}</span>
            </button>

            {incident ? (
              <div className="flex flex-wrap items-center gap-2 min-w-0">
                <span className="font-mono text-xs font-semibold text-[var(--cc-accent-fg)]">
                  {incident.incident_id}
                </span>
                <h1 className="text-sm font-semibold text-[var(--cc-text)] truncate max-w-md">
                  {incident.title}
                </h1>
                <IncidentStatusBadge status={incident.status} />
                <SeverityBadge severity={incident.severity} />
                {paused && (
                  <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border border-[var(--cc-warning-border)]">
                    PAUSED
                  </span>
                )}
              </div>
            ) : (
              <span className="text-xs font-medium text-[var(--cc-text-muted)]">
                Voice-First Investigation
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            {incident && (
              <>
                {canDraftProposal && (
                  <button
                    type="button"
                    disabled={draftingProposal}
                    onClick={handleDraftProposal}
                    className="min-h-[34px] inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold disabled:opacity-50"
                  >
                    <ShieldCheck className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>{draftingProposal ? 'Drafting…' : 'Draft Proposal'}</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={handleExportHandover}
                  className="min-h-[34px] inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium"
                >
                  <Download className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                  <span>{handoverCopied ? 'Copied Handover' : 'Copy Handover'}</span>
                </button>
                <button
                  type="button"
                  disabled={exportingReport}
                  onClick={handleDownloadRedactedReport}
                  className="min-h-[34px] inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium disabled:opacity-50"
                >
                  <Download className="w-3.5 h-3.5 text-[var(--cc-success-fg)]" aria-hidden="true" />
                  <span>{exportingReport ? 'Exporting…' : 'Redacted Report'}</span>
                </button>
              </>
            )}

            <button
              type="button"
              onClick={() => setMobileInspectorOpen(true)}
              className="lg:hidden min-h-[36px] inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
            >
              <FileSearch className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              <span>Inspector</span>
            </button>

            <button
              type="button"
              onClick={() => setDesktopInspectorOpen((v) => !v)}
              aria-label={desktopInspectorOpen ? 'Collapse evidence inspector' : 'Expand evidence inspector'}
              className="hidden lg:inline-flex min-h-[34px] items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)] text-xs font-medium"
            >
              {desktopInspectorOpen ? (
                <PanelRightClose className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              ) : (
                <PanelRightOpen className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              )}
              <span>Inspector</span>
            </button>
          </div>
        </div>

        {/* Main Scroll Area */}
        <div
          ref={scrollContainerRef}
          onScroll={handleMainScroll}
          className="relative flex-1 min-h-0 overflow-y-auto px-4 sm:px-6 py-5 space-y-5"
        >
          {!incident ? (
            <div className="max-w-3xl mx-auto w-full py-2 sm:py-6 flex flex-col items-center gap-7">
              {/* Unboxed Voice-First Hero */}
              <div className="w-full flex flex-col items-center text-center gap-4">
                <VoiceLiveBar
                  session={session}
                  incidentId={null}
                  pendingProposal={null}
                  voiceStatusInfo={voiceStatusInfo}
                  languageHint={languageHint}
                  variant="hero"
                  investigatingExternal={sendingTurn || launchingScenario !== null}
                  onLanguageHintChange={handleLanguageHintChange}
                  onVoiceStateChange={(st, native) => {
                  onVoiceStateChange?.(st, native);
                  if (['ready', 'error', 'disconnected', 'unavailable'].includes(st)) {
                    setActiveVoiceTool(null);
                  }
                }}
                  onTranscriptEvent={handleVoiceTranscriptEvent}
                  onProposalReadback={() => {
                    loadRecentIncidents();
                  }}
                  onConfirmationFeedback={(fb) => {
                    setVoiceFeedback(fb);
                  }}
                  onSessionBudget={() => {
                    onRefreshSession?.();
                  }}
                  onInvestigationUpdated={(msg) => {
                    const updatedId = msg?.incident_id ? String(msg.incident_id) : null;
                    if (updatedId) {
                      onSelectIncident(updatedId);
                      loadIncidentBundle(updatedId, { force: true });
                    }
                    loadRecentIncidents();
                    onRefreshSession?.();
                  }}
                  onToolEvent={(evt) => {
                    const evType = String(evt.type || '');
                    const toolName = String(evt.tool_name || 'tool');
                    if (evType === 'tool_started') {
                      setActiveVoiceTool({
                        name: toolName,
                        callId: evt.call_id ? String(evt.call_id) : undefined,
                        status: 'running',
                      });
                    } else {
                      setActiveVoiceTool(null);
                      const updatedId = evt?.incident_id ? String(evt.incident_id) : null;
                      if (updatedId) {
                        onSelectIncident(updatedId);
                        loadIncidentBundle(updatedId, { force: true });
                      }
                      loadRecentIncidents();
                      onRefreshSession?.();
                    }
                  }}
                  onFallbackToText={(corrected) => setComposerText(corrected)}
                  onMicDenied={() => composerInputRef.current?.focus()}
                  onAuthRequired={onOpenSessionModal}
                />

                <div className="space-y-2 max-w-xl">
                  <h1 className="text-2xl sm:text-4xl font-semibold tracking-tight text-[var(--cc-text)] text-balance">
                    Every incident has a cause. <span className="whitespace-nowrap">Just ask.</span>
                  </h1>
                  <p className="text-sm text-[var(--cc-text-muted)] leading-relaxed">
                    Investigate live outages hands-free by voice or text, inspect pinned code &amp; log evidence, and verify fixes before closing.
                  </p>
                </div>
              </div>

              {/* Cohesive Centered Composer */}
              {composerBlock}

              {/* Curated Live Discovery Scenarios */}
              <div className="w-full space-y-3">
                <div className="flex items-center justify-between flex-wrap gap-2">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)] flex items-center gap-1.5">
                    <Sparkles className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                    <span>Live Failure Scenarios</span>
                  </h2>
                  <button
                    type="button"
                    onClick={onNavigateSandbox}
                    className="text-xs font-medium text-[var(--cc-accent-fg)] hover:underline inline-flex items-center gap-1"
                  >
                    <FlaskConical className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Customize in Sandbox</span>
                  </button>
                </div>

                <div className="grid grid-cols-1 md:grid-cols-2 gap-3.5">
                  <button
                    type="button"
                    disabled={launchingScenario !== null || sendingTurn}
                    onClick={() => handleLaunchScenario('A')}
                    className="group text-left p-4 rounded-2xl bg-[var(--cc-surface)] hover:border-[var(--cc-accent-border)] border border-[var(--cc-border)] transition-all space-y-2.5 shadow-[var(--cc-shadow-sm)] disabled:opacity-50"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-[var(--cc-accent-fg)]">
                        Scenario A · Midnight Settlement
                      </span>
                      <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">
                        ₹45,000 @ 00:30 IST
                      </span>
                    </div>
                    <p className="text-xs text-[var(--cc-text)] leading-relaxed">
                      <strong>Problem &amp; failure:</strong> Same-day transfer immediately rejects with a processing-window error during early morning hours.
                    </p>
                    <p className="text-[11px] text-[var(--cc-text-muted)] leading-relaxed">
                      <strong>Investigate:</strong> Clock boundaries, gateway logs, runbooks &amp; handler code.
                    </p>
                    <div className="pt-1 flex items-center gap-1 text-xs font-semibold text-[var(--cc-accent-fg)]">
                      <span>{launchingScenario === 'A' ? 'Starting investigation…' : 'Start Scenario A'}</span>
                      <ArrowRight className="w-3.5 h-3.5 transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                    </div>
                  </button>

                  <button
                    type="button"
                    disabled={launchingScenario !== null || sendingTurn}
                    onClick={() => handleLaunchScenario('B')}
                    className="group text-left p-4 rounded-2xl bg-[var(--cc-surface)] hover:border-[var(--cc-accent-border)] border border-[var(--cc-border)] transition-all space-y-2.5 shadow-[var(--cc-shadow-sm)] disabled:opacity-50"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold text-[var(--cc-accent-fg)]">
                        Scenario B · High-Value Transfer
                      </span>
                      <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">
                        ₹1,00,000 @ 12:00 IST
                      </span>
                    </div>
                    <p className="text-xs text-[var(--cc-text)] leading-relaxed">
                      <strong>Problem &amp; failure:</strong> Boundary daytime transfer hits an unexpected rejection or fee calculation mismatch.
                    </p>
                    <p className="text-[11px] text-[var(--cc-text-muted)] leading-relaxed">
                      <strong>Investigate:</strong> Limit checks, fee calculation behavior &amp; transaction ledger.
                    </p>
                    <div className="pt-1 flex items-center gap-1 text-xs font-semibold text-[var(--cc-accent-fg)]">
                      <span>{launchingScenario === 'B' ? 'Starting investigation…' : 'Start Scenario B'}</span>
                      <ArrowRight className="w-3.5 h-3.5 transition-transform group-hover:translate-x-0.5" aria-hidden="true" />
                    </div>
                  </button>
                </div>

                {/* Bring Your Own Issue (Collapsible Inline Form) */}
                <div className="pt-1">
                  <button
                    type="button"
                    onClick={() => setShowCustomCreator((v) => !v)}
                    aria-expanded={showCustomCreator}
                    className="inline-flex items-center gap-2 text-xs font-medium text-[var(--cc-text-secondary)] hover:text-[var(--cc-text)] py-1.5"
                  >
                    <FilePlus2 className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                    <span>Bring your own sanitized incident</span>
                    {showCustomCreator ? (
                      <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
                    )}
                  </button>

                  {showCustomCreator && (
                    <form
                      onSubmit={handleCreateCustomIncident}
                      className="mt-2 p-4 rounded-2xl bg-[var(--cc-surface)] border border-[var(--cc-border)] space-y-3 shadow-[var(--cc-shadow-sm)]"
                    >
                      <div className="text-[11px] text-[var(--cc-text-muted)]">
                        Synthetic or scrubbed details only — personal tokens are redacted automatically.
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                        <div className="sm:col-span-2">
                          <label htmlFor="custom-inc-title" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                            Symptom Summary
                          </label>
                          <input
                            id="custom-inc-title"
                            type="text"
                            value={customTitle}
                            onChange={(e) => setCustomTitle(e.target.value)}
                            maxLength={200}
                            placeholder="e.g., Checkout webhook returning 502 after deploy"
                            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                            required
                          />
                        </div>
                        <div>
                          <label htmlFor="custom-inc-sev" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                            Severity
                          </label>
                          <select
                            id="custom-inc-sev"
                            value={customSeverity}
                            onChange={(e) => setCustomSeverity(e.target.value as 'P1' | 'P2' | 'P3' | 'P4')}
                            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                          >
                            <option value="P1">P1 (Critical)</option>
                            <option value="P2">P2 (High)</option>
                            <option value="P3">P3 (Medium)</option>
                            <option value="P4">P4 (Low)</option>
                          </select>
                        </div>
                      </div>
                      <div>
                        <label htmlFor="custom-inc-desc" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                          Observed Symptoms &amp; Context
                        </label>
                        <textarea
                          id="custom-inc-desc"
                          rows={2}
                          value={customDescription}
                          onChange={(e) => setCustomDescription(e.target.value)}
                          maxLength={2000}
                          placeholder="Paste sanitized error messages, timestamps, or behavior…"
                          className="w-full p-2.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
                          required
                        />
                      </div>
                      <div className="flex flex-wrap items-end justify-between gap-2">
                        <div className="flex-1 min-w-[180px]">
                          <label htmlFor="custom-inc-trace" className="block text-xs text-[var(--cc-text-secondary)] mb-1">
                            Trace ID (optional)
                          </label>
                          <input
                            id="custom-inc-trace"
                            type="text"
                            value={customTraceId}
                            onChange={(e) => setCustomTraceId(e.target.value)}
                            maxLength={128}
                            placeholder="Optional trace reference"
                            className="w-full min-h-[38px] px-3 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs font-mono text-[var(--cc-text)]"
                          />
                        </div>
                        <button
                          type="submit"
                          disabled={launchingScenario !== null || !canMutate}
                          className="min-h-[40px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold disabled:opacity-50"
                        >
                          <Send className="w-3.5 h-3.5" aria-hidden="true" />
                          <span>{launchingScenario === 'C' ? 'Creating…' : 'Create & Investigate'}</span>
                        </button>
                      </div>
                    </form>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <div className="max-w-4xl mx-auto w-full space-y-4">
              {/* Investigation State Classification Pill Bar */}
              <div
                aria-label="Investigation progress stage"
                className="flex flex-wrap items-center gap-1.5 p-2 rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] text-[11px]"
              >
                {[
                  { id: 'in_progress', label: 'Investigation in progress' },
                  { id: 'evidence_discovered', label: 'Evidence discovered' },
                  { id: 'suspected', label: 'Suspected root cause' },
                  { id: 'verified_finding', label: 'Verified finding' },
                  { id: 'insufficient', label: 'Insufficient evidence' },
                  { id: 'proposed', label: 'Proposed correction' },
                ].map((st) => {
                  const isCurrent = activeStage === st.id;
                  return (
                    <span
                      key={st.id}
                      className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-lg font-medium border transition-colors ${
                        isCurrent
                          ? st.id === 'verified_finding'
                            ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)] font-semibold'
                            : st.id === 'insufficient'
                              ? 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)] font-semibold'
                              : 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)] font-semibold'
                          : 'bg-transparent text-[var(--cc-text-muted)] border-transparent'
                      }`}
                    >
                      {isCurrent ? (
                        <CheckCircle2 className="w-3 h-3 shrink-0" aria-hidden="true" />
                      ) : (
                        <HelpCircle className="w-3 h-3 shrink-0 opacity-40" aria-hidden="true" />
                      )}
                      <span>{st.label}</span>
                    </span>
                  );
                })}
              </div>

              {/* Concise Incident Summary + Steering Controls */}
              <div className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] text-[var(--cc-text)] p-4 text-xs space-y-3 shadow-[var(--cc-shadow-sm)]">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-[var(--cc-text-muted)]">
                    Trace <strong className="text-[var(--cc-text)]">{incident.trace_id}</strong> · Bad{' '}
                    <strong className="text-[var(--cc-accent-fg)]">{incident.bad_sha.slice(0, 10)}</strong>
                    {incident.fixed_sha && (
                      <>
                        {' '}
                        · Fixed <strong className="text-[var(--cc-success-fg)]">{incident.fixed_sha.slice(0, 10)}</strong>
                      </>
                    )}
                  </span>
                  <div className="flex items-center gap-2 flex-wrap">
                    {routingDecision && (
                      <span className="font-mono text-[11px] px-2 py-0.5 rounded-md bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text-secondary)]">
                        {routingDecision.route} · {routingDecision.model}
                      </span>
                    )}
                    {typeof latestMeasurements?.latency_ms === 'number' && (
                      <span className="font-mono text-[11px] px-2 py-0.5 rounded-md bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text-secondary)]">
                        {latestMeasurements.latency_ms}ms
                        {typeof latestMeasurements.tokens === 'number'
                          ? ` · ${latestMeasurements.tokens} tok`
                          : ''}
                      </span>
                    )}
                    {incident.policy_action && <VerificationBadge level={incident.policy_action} />}
                  </div>
                </div>

                <p className="text-[var(--cc-text-secondary)] text-xs sm:text-sm leading-relaxed">
                  {incident.description}
                </p>

                {incident.status !== 'RESOLVED' && (sendingTurn || paused || incident.status === 'INVESTIGATING' || incident.status === 'VERIFYING') && (
                  <div className="pt-2.5 border-t border-[var(--cc-border)] flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] text-[var(--cc-text-muted)]">
                      {reconcilingTurn
                        ? 'Syncing latest investigation state from server…'
                        : 'Steer investigation live or pause/stop active execution.'}
                    </span>
                    <div className="flex items-center gap-1.5 flex-wrap">
                      {!paused ? (
                        <button
                          type="button"
                          disabled={steeringBusy || !canMutate}
                          onClick={handlePause}
                          className="min-h-[34px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] text-xs font-medium text-[var(--cc-warning-fg)] disabled:opacity-40"
                        >
                          <Pause className="w-3.5 h-3.5" aria-hidden="true" />
                          <span>Pause</span>
                        </button>
                      ) : (
                        <button
                          type="button"
                          disabled={steeringBusy || !canMutate}
                          onClick={handleResume}
                          className="min-h-[34px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-success-soft)] border border-[var(--cc-success-border)] text-xs font-semibold text-[var(--cc-success-fg)] disabled:opacity-40"
                        >
                          <Play className="w-3.5 h-3.5" aria-hidden="true" />
                          <span>Resume</span>
                        </button>
                      )}
                      <button
                        type="button"
                        disabled={steeringBusy || (!sendingTurn && !canMutate)}
                        onClick={handleStop}
                        className="min-h-[34px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs font-semibold text-[var(--cc-danger-fg)] disabled:opacity-40"
                      >
                        <Square className="w-3 h-3" aria-hidden="true" />
                        <span>Stop</span>
                      </button>
                    </div>
                  </div>
                )}
                {reportNotice && (
                  <div className="pt-2 text-[11px] font-mono text-[var(--cc-success-fg)]">
                    {reportNotice}
                  </div>
                )}
              </div>

              {/* Genuine Agent Activity Timeline */}
              {liveActivityFeed.length > 0 && (
                <div className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-3.5 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)] flex items-center gap-1.5">
                      <Activity className="w-3.5 h-3.5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
                      <span>Agent Activity Timeline</span>
                    </span>
                    <button
                      type="button"
                      onClick={() => openInspectorTab('trace')}
                      className="text-[11px] font-medium text-[var(--cc-accent-fg)] hover:underline"
                    >
                      Inspect Full Trace ({events.length})
                    </button>
                  </div>
                  <ol className="flex flex-wrap gap-1.5">
                    {liveActivityFeed.map((evt) => {
                      const lat =
                        typeof evt.payload?.latency_ms === 'number'
                          ? ` · ${evt.payload.latency_ms}ms`
                          : '';
                      return (
                        <li
                          key={evt.event_id}
                          className="inline-flex items-center gap-1 text-[11px] font-mono px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text-secondary)]"
                        >
                          <span>{formatActivityLabel(evt)}</span>
                          {lat && <span className="text-[var(--cc-accent-fg)]">{lat}</span>}
                        </li>
                      );
                    })}
                  </ol>
                </div>
              )}

              {/* Independent Verification Summary */}
              {independentVerification &&
                (independentVerification.invoked ||
                  independentVerification.status !== 'skipped') && (
                  <div className="rounded-2xl border border-[var(--cc-border)] bg-[var(--cc-surface)] p-3.5 space-y-2">
                    <button
                      type="button"
                      onClick={() => setVerificationExpanded((v) => !v)}
                      aria-expanded={verificationExpanded}
                      className="w-full flex items-center justify-between gap-2 text-left"
                    >
                      <div className="flex items-center gap-2 flex-wrap">
                        <ShieldCheck className="w-4 h-4 text-[var(--cc-success-fg)]" aria-hidden="true" />
                        <span className="text-xs font-semibold text-[var(--cc-text)]">
                          Independent Verification
                        </span>
                        <span
                          className={`text-[11px] font-mono px-2 py-0.5 rounded-md border ${
                            independentVerification.status === 'agreed'
                              ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
                              : independentVerification.status === 'disputed' ||
                                  independentVerification.status === 'clarification_needed'
                                ? 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]'
                                : 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-secondary)] border-[var(--cc-border)]'
                          }`}
                        >
                          {independentVerification.status}
                        </span>
                        {typeof independentVerification.latency_ms === 'number' && (
                          <span className="text-[11px] font-mono text-[var(--cc-text-muted)]">
                            {independentVerification.latency_ms}ms
                          </span>
                        )}
                      </div>
                      {verificationExpanded ? (
                        <ChevronDown className="w-4 h-4 text-[var(--cc-text-muted)]" aria-hidden="true" />
                      ) : (
                        <ChevronRight className="w-4 h-4 text-[var(--cc-text-muted)]" aria-hidden="true" />
                      )}
                    </button>

                    {verificationExpanded && (
                      <div className="pt-2.5 border-t border-[var(--cc-border)] text-xs space-y-2">
                        {independentVerification.findings.length > 0 && (
                          <div>
                            <div className="text-[11px] font-semibold text-[var(--cc-text-muted)] mb-1">
                              Findings
                            </div>
                            <ul className="list-disc pl-4 space-y-0.5 text-[var(--cc-text-secondary)]">
                              {independentVerification.findings.map((f, idx) => (
                                <li key={idx}>{f}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {independentVerification.disagreements.length > 0 && (
                          <div>
                            <div className="text-[11px] font-semibold text-[var(--cc-warning-fg)] mb-1">
                              Disagreements
                            </div>
                            <ul className="list-disc pl-4 space-y-0.5 text-[var(--cc-warning-fg)]">
                              {independentVerification.disagreements.map((d, idx) => (
                                <li key={idx}>{d}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {independentVerification.clarification_question && (
                          <div className="p-2.5 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)]">
                            <strong>Clarification:</strong> {independentVerification.clarification_question}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

              {/* Grounded Artifacts */}
              {artifacts.length > 0 && (
                <div className="space-y-3">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)]">
                    Grounded Artifacts ({artifacts.length})
                  </h2>
                  <div className="grid grid-cols-1 gap-3">
                    {artifacts.map((art) => (
                      <ArtifactCard
                        key={art.artifact_id}
                        artifact={art}
                        onInspectEvidence={setInspectedCard}
                        onJumpToInspector={(tab) => openInspectorTab(tab)}
                      />
                    ))}
                  </div>
                </div>
              )}

              {/* Investigation Conversation Thread */}
              {thread.length > 0 && (
                <div className="space-y-3">
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)]">
                    Investigation Thread
                  </h2>
                  {thread.map((msg) => (
                    <div
                      key={msg.id}
                      className={`rounded-2xl p-4 border text-sm space-y-2 ${
                        msg.role === 'user'
                          ? 'bg-[var(--cc-accent-soft)] text-[var(--cc-text)] border-[var(--cc-accent-border)] ml-0 sm:ml-10'
                          : 'bg-[var(--cc-surface)] text-[var(--cc-text)] border-[var(--cc-border)] mr-0 sm:mr-10 shadow-[var(--cc-shadow-sm)]'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-mono font-semibold text-[var(--cc-accent-fg)]">
                          {msg.role === 'user' ? 'Operator' : 'CauseCall'}
                          {msg.modality === 'voice' ? ' (Voice)' : ''}
                        </span>
                        <div className="flex items-center gap-2">
                          {msg.streaming && (
                            <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)]">
                              Live
                            </span>
                          )}
                          {msg.interrupted && (
                            <span className="font-mono text-[10px] px-1.5 py-0.5 rounded bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)]">
                              Interrupted
                            </span>
                          )}
                          {typeof msg.measurements?.latency_ms === 'number' && (
                            <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">
                              {msg.measurements.latency_ms}ms
                            </span>
                          )}
                          {msg.verificationLevel && <VerificationBadge level={msg.verificationLevel} />}
                          <span className="font-mono text-[11px] text-[var(--cc-text-muted)]">
                            {new Date(msg.ts).toLocaleTimeString()}
                          </span>
                        </div>
                      </div>
                      <p className="text-[var(--cc-text)] text-sm whitespace-pre-wrap leading-relaxed">
                        {msg.text}
                      </p>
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

              {/* Governed Remediation Proposal & Verification Card (placed right below thread for natural top-down review) */}
              <div ref={approvalSectionRef}>
                <ApprovalCard
                  incident={incident}
                  proposal={activeProposal}
                  operation={activeOperation}
                  verifications={verifications}
                  session={session}
                  voiceFeedback={voiceFeedback}
                  onUpdated={async () => {
                    await loadIncidentBundle(incident.incident_id, { force: true });
                    await loadRecentIncidents();
                    await onRefreshSession?.();
                  }}
                  onOpenSessionModal={onOpenSessionModal}
                  onOpenAuditDrawer={() => onOpenAuditDrawer(incident.incident_id)}
                />
              </div>
              <div ref={threadEndRef} />
            </div>
          )}
        </div>

        {/* Floating Jump to Latest control (right-aligned so it never covers timeline chips) */}
        {incident && hasNewBelow && (
          <div className="relative h-0 flex justify-end px-5 pointer-events-none z-30">
            <button
              type="button"
              onClick={jumpToLatest}
              className="pointer-events-auto -translate-y-10 px-3 py-1 rounded-full bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border-strong)] shadow-[var(--cc-shadow-md)] text-xs font-medium hover:bg-[var(--cc-surface)]"
            >
              Jump to latest ↓
            </button>
          </div>
        )}

        {/* Docked Sticky Action Strip + Voice + Composer ONLY when an active incident is selected */}
        {incident && (
          <div
            className="shrink-0 z-20 border-t border-[var(--cc-border)] backdrop-blur-md px-3 sm:px-5 py-2.5 pb-[calc(0.65rem+env(safe-area-inset-bottom))]"
            style={{ backgroundColor: 'var(--cc-canvas-glass)' }}
          >
            <div className="max-w-4xl mx-auto w-full space-y-2">
              {dockActionError && (
                <div
                  role="alert"
                  className="px-3 py-1.5 rounded-xl bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)] flex items-center justify-between gap-2"
                >
                  <span>{dockActionError}</span>
                  <button
                    type="button"
                    onClick={() => setDockActionError(null)}
                    className="text-[11px] font-medium underline"
                  >
                    Dismiss
                  </button>
                </div>
              )}

              {isPendingProposal && activeProposal && (
                <div className="rounded-xl border border-[#15803D]/40 bg-[var(--cc-success-soft)] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex items-center gap-2 flex-wrap">
                      <ShieldCheck className="w-4 h-4 text-[var(--cc-success-fg)] shrink-0" aria-hidden="true" />
                      <span className="font-semibold text-[var(--cc-text)]">
                        Approval Required:
                      </span>
                      <span className="font-mono text-[11px] px-1.5 py-0.5 rounded bg-[var(--cc-surface)] border border-[var(--cc-border)] text-[var(--cc-text)]">
                        {activeProposal.challenge_id}
                      </span>
                      <span className="text-[var(--cc-text-secondary)] truncate">
                        {activeProposal.canonical_payload?.title || activeProposal.action_kind}
                      </span>
                    </div>
                    {voiceFeedback && (
                      <div className="text-[11px] text-[var(--cc-text-secondary)] truncate">
                        Voice ({voiceFeedback.intent}): {voiceFeedback.reason || voiceFeedback.transcript}
                      </div>
                    )}
                  </div>
                  <div className="flex items-center gap-2 shrink-0 flex-wrap">
                    <button
                      type="button"
                      onClick={() => approvalSectionRef.current?.scrollIntoView({ behavior: 'smooth', block: 'center' })}
                      className="min-h-[36px] px-3 py-1 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)] font-medium"
                    >
                      Inspect Diff &amp; Edit
                    </button>
                    <button
                      type="button"
                      disabled={dockActionBusy || !canMutate}
                      onClick={handleDockQuickApprove}
                      className="min-h-[36px] inline-flex items-center gap-1.5 px-3.5 py-1 rounded-lg bg-[#15803D] hover:bg-[#166534] text-white font-semibold disabled:opacity-40 shadow-[var(--cc-shadow-sm)]"
                    >
                      <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>{dockActionBusy ? 'Executing…' : 'Approve & Execute'}</span>
                    </button>
                  </div>
                </div>
              )}

              {!isPendingProposal && (activeOperation?.status === 'UNKNOWN' || activeOperation?.status === 'PARTIAL') && (
                <div className="rounded-xl border border-[var(--cc-warning-border)] bg-[var(--cc-warning-soft)] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-[var(--cc-warning-fg)] font-medium">
                    Execution outcome pending verification ({activeOperation.status}). Reconcile before retrying.
                  </span>
                  <button
                    type="button"
                    disabled={dockActionBusy || !canMutate}
                    onClick={handleDockQuickReconcile}
                    className="min-h-[36px] inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-[var(--cc-warning)] text-slate-950 font-semibold disabled:opacity-40"
                  >
                    <RefreshCw className={`w-3.5 h-3.5 ${dockActionBusy ? 'animate-spin' : ''}`} aria-hidden="true" />
                    <span>{dockActionBusy ? 'Reconciling…' : 'Reconcile Status'}</span>
                  </button>
                </div>
              )}

              {!isPendingProposal &&
                incident.status !== 'RESOLVED' &&
                activeOperation?.status === 'COMPLETED' &&
                activeOperation.effects?.sandbox_stage === 'VERIFIED' && (
                  <div className="rounded-xl border border-[var(--cc-accent-border)] bg-[var(--cc-accent-soft)] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                    <span className="text-[var(--cc-text)] font-medium">
                      Fixed artifact staged. Replay same failing transaction to verify resolution &amp; close:
                    </span>
                    <button
                      type="button"
                      disabled={dockActionBusy || !canMutate}
                      onClick={handleDockQuickVerify}
                      className="min-h-[36px] inline-flex items-center gap-1.5 px-3.5 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold disabled:opacity-40"
                    >
                      <FlaskConical className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>{dockActionBusy ? 'Verifying…' : 'Verify Fixed Artifact & Close'}</span>
                    </button>
                  </div>
                )}

              {!isPendingProposal && canDraftProposal && (
                <div className="rounded-xl border border-[var(--cc-accent-border)] bg-[var(--cc-accent-soft)] px-3 py-2 flex flex-wrap items-center justify-between gap-2 text-xs">
                  <span className="text-[var(--cc-text)] font-medium">
                    Root cause verified — draft the governed remediation proposal for review:
                  </span>
                  <button
                    type="button"
                    disabled={draftingProposal}
                    onClick={handleDraftProposal}
                    className="min-h-[36px] inline-flex items-center gap-1.5 px-3.5 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold disabled:opacity-50"
                  >
                    <ShieldCheck className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>{draftingProposal ? 'Drafting…' : 'Draft Proposal'}</span>
                  </button>
                </div>
              )}

              {activeVoiceTool && activeVoiceTool.status === 'running' && (
                <div className="flex items-center gap-2 px-3 py-1 rounded-full bg-[var(--cc-surface)] border border-[var(--cc-border)] text-[11px] text-[var(--cc-text-secondary)] w-fit shadow-[var(--cc-shadow-sm)]">
                  <span className="w-2 h-2 rounded-full bg-[var(--cc-accent-fg)] animate-pulse" aria-hidden="true" />
                  <span className="font-mono text-[var(--cc-accent-fg)]">{activeVoiceTool.name}</span>
                  <span>running backend check…</span>
                </div>
              )}
              <VoiceLiveBar
                session={session}
                incidentId={incident.incident_id}
                stateSyncKey={`${incident.incident_id}:${incident.revision}:${incident.status}:${activeProposal?.proposal_id || ''}:${activeProposal?.status || ''}:${activeOperation?.status || ''}`}
                pendingProposal={activeProposal}
                voiceStatusInfo={voiceStatusInfo}
                languageHint={languageHint}
                variant="dock"
                investigatingExternal={sendingTurn}
                onLanguageHintChange={handleLanguageHintChange}
                onAuthRequired={onOpenSessionModal}
                onVoiceStateChange={(st, native) => {
                  onVoiceStateChange?.(st, native);
                  if (['ready', 'error', 'disconnected', 'unavailable'].includes(st)) {
                    setActiveVoiceTool(null);
                  }
                }}
                onTranscriptEvent={handleVoiceTranscriptEvent}
                onProposalReadback={() => {
                  loadIncidentBundle(incident.incident_id);
                }}
                onConfirmationFeedback={(fb) => {
                  setVoiceFeedback(fb);
                }}
                onSessionBudget={() => {
                  onRefreshSession?.();
                }}
                onInvestigationUpdated={() => {
                  loadIncidentBundle(incident.incident_id, { force: true });
                  loadRecentIncidents();
                  onRefreshSession?.();
                }}
                onToolEvent={(evt) => {
                  const evType = String(evt.type || '');
                  const toolName = String(evt.tool_name || 'tool');
                  if (evType === 'tool_started') {
                    setActiveVoiceTool({
                      name: toolName,
                      callId: evt.call_id ? String(evt.call_id) : undefined,
                      status: 'running',
                    });
                  } else {
                    setActiveVoiceTool(null);
                    if (evType === 'tool_completed' && (toolName === 'propose_action' || toolName === 'investigate_incident')) {
                      loadIncidentBundle(incident.incident_id, { force: true });
                      loadRecentIncidents();
                      onRefreshSession?.();
                    }
                  }
                }}
                onFallbackToText={(corrected) => setComposerText(corrected)}
                onMicDenied={() => composerInputRef.current?.focus()}
              />
              {composerBlock}
            </div>
          </div>
        )}
      </section>

      {/* Desktop Right Evidence & Audit Inspector (360px collapsible, hidden by default) */}
      {desktopInspectorOpen && (
        <aside
          aria-label="Evidence and audit inspector"
          className="hidden lg:block w-[360px] shrink-0 border-l border-[var(--cc-border)]"
        >
          {inspectorContent}
        </aside>
      )}

      {/* Mobile Left Incidents Drawer */}
      {mobileRailOpen && (
        <div
          className="fixed inset-0 z-50 lg:hidden flex bg-[var(--cc-backdrop)] backdrop-blur-sm"
          onClick={() => setMobileRailOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Incident history drawer"
        >
          <div
            className="w-72 max-w-[85vw] h-full border-r border-[var(--cc-border)] flex flex-col bg-[var(--cc-surface)]"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="p-3 border-b border-[var(--cc-border)] flex items-center justify-between">
              <span className="text-sm font-semibold text-[var(--cc-text)]">Incidents</span>
              <button
                type="button"
                onClick={() => setMobileRailOpen(false)}
                aria-label="Close incidents drawer"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:bg-[var(--cc-surface-alt)]"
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
          className="fixed inset-0 z-50 lg:hidden flex items-end bg-[var(--cc-backdrop)] backdrop-blur-sm"
          onClick={() => setMobileInspectorOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Evidence inspector sheet"
        >
          <div
            className="w-full h-[78vh] rounded-t-2xl border-t border-[var(--cc-border)] bg-[var(--cc-surface)] flex flex-col overflow-hidden"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="px-4 py-2.5 border-b border-[var(--cc-border)] flex items-center justify-between">
              <span className="text-sm font-semibold text-[var(--cc-text)]">
                Evidence &amp; Trace Inspector
              </span>
              <button
                type="button"
                onClick={() => setMobileInspectorOpen(false)}
                aria-label="Close inspector sheet"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:bg-[var(--cc-surface-alt)]"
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
