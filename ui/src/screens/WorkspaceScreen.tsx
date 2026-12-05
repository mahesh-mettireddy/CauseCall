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
  getIncidentDetail,
  listIncidents,
  pauseIncident,
  resumeIncident,
  stopIncident,
  submitIncidentTurn,
  subscribeIncidentEvents,
  uploadIngestFile,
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
  Activity,
  AlertCircle,
  ChevronDown,
  ChevronRight,
  Compass,
  Download,
  FilePlus2,
  FileSearch,
  FlaskConical,
  ListFilter,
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
  verificationLevel?: string | null;
  artifacts?: TypedArtifact[];
  modality?: 'text' | 'voice';
  measurements?: TurnMeasurements;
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
    if (art.kind === 'evidence_card') {
      const d = art.data || {};
      if (d.card && typeof d.card === 'object') {
        cards.push(d.card as EvidenceCard);
      } else {
        cards.push({
          card_id: String(d.card_id || art.artifact_id),
          specialist: String(d.specialist || 'Verifier'),
          source_type: (d.source_type as EvidenceCard['source_type']) || 'log',
          pointer:
            (d.pointer as Record<string, any>) || {
              source_id: art.provenance_key || art.artifact_id,
            },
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
      return `Investigation stopped`;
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
  selectedIncidentId,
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
  const [routingDecision, setRoutingDecision] = useState<RoutingDecision | null>(null);
  const [independentVerification, setIndependentVerification] =
    useState<IndependentVerificationSummary | null>(null);
  const [verificationExpanded, setVerificationExpanded] = useState(false);
  const [latestMeasurements, setLatestMeasurements] = useState<TurnMeasurements | null>(null);

  const [thread, setThread] = useState<ChatThreadEntry[]>([]);
  const [composerText, setComposerText] = useState('');
  const [steeringMode, setSteeringMode] = useState<'guide' | 'redirect'>('guide');
  const [selectedContextArtifactId, setSelectedContextArtifactId] = useState<string>('');
  const [sendingTurn, setSendingTurn] = useState(false);
  const [paused, setPaused] = useState(false);
  const [steeringBusy, setSteeringBusy] = useState(false);
  const [launchingScenario, setLaunchingScenario] = useState<'A' | 'B' | 'C' | null>(null);
  const [turnError, setTurnError] = useState<string | null>(null);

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
  const [languageHint, setLanguageHint] = useState('');

  const turnAbortRef = useRef<AbortController | null>(null);
  const threadEndRef = useRef<HTMLDivElement>(null);
  const composerInputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  const isReviewer = session?.role === 'reviewer';
  const canMutate = session?.role === 'reviewer' || session?.role === 'visitor';

  const loadRecentIncidents = useCallback(async () => {
    setLoadingList(true);
    try {
      const items = await listIncidents({ limit: 25 });
      setRecentIncidents(items);
    } catch {
      // Non-blocking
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
      let latestIndep: IndependentVerificationSummary | null = null;
      let latestRoute: RoutingDecision | null = null;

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
        } else if (evt.type === 'independent_verification' && evt.payload) {
          latestIndep = evt.payload as unknown as IndependentVerificationSummary;
        } else if (evt.type === 'route_selected' && evt.payload) {
          latestRoute = evt.payload as unknown as RoutingDecision;
        }
      }
      if (latestIndep) setIndependentVerification(latestIndep);
      if (latestRoute) setRoutingDecision(latestRoute);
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
      setReportTrust(undefined);
      setRoutingDecision(null);
      setIndependentVerification(null);
      setLatestMeasurements(null);
      setThread([]);
      setPaused(false);
      return;
    }
    loadIncidentBundle(selectedIncidentId);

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
        uploaded.push(res);
      }
      const next = [...attachments, ...uploaded];
      setAttachments(next);
      if (incident) {
        await attachFilesToIncident(incident.incident_id, uploaded).catch(() => {});
      }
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
    setPaused(false);

    const optimisticUser: ChatThreadEntry = {
      id: `local-${Date.now()}`,
      role: 'user',
      text: messageText,
      ts: new Date().toISOString(),
      modality: 'text',
    };
    setThread((prev) => [...prev, optimisticUser]);

    turnAbortRef.current?.abort();
    const abortCtrl = new AbortController();
    turnAbortRef.current = abortCtrl;

    try {
      if (attachedList.length > 0) {
        await attachFilesToIncident(
          targetIncident.incident_id,
          attachedList,
          abortCtrl.signal
        ).catch(() => {});
      }
      const resp = await submitIncidentTurn(
        targetIncident.incident_id,
        {
          message: messageText,
          selected_artifact_id: selectedContextArtifactId || undefined,
          expected_revision: targetIncident.revision,
          client_request_id:
            typeof crypto !== 'undefined' && crypto.randomUUID
              ? crypto.randomUUID()
              : `turn-${Date.now()}`,
          modality: 'text',
          language_hint: languageHint || undefined,
          steering_action: steeringAction,
          attachment_ids: attachedList.map((a) => a.attachment_id),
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
          measurements: resp.measurements,
        },
      ]);
      setAttachments([]);
      await loadIncidentBundle(targetIncident.incident_id);
      await loadRecentIncidents();
      await onRefreshSession?.();
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') {
        setTurnError('Investigation turn stopped.');
        return;
      }
      if (err instanceof CauseCallApiError && err.status === 409) {
        await loadIncidentBundle(targetIncident.incident_id);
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
    if (!rawText || sendingTurn) return;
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
    setTurnError(null);
    setLaunchingScenario('C');
    try {
      const created = await createIncident({
        title: rawText.slice(0, 120),
        description:
          attachments.length > 0
            ? `${rawText}\n\nAttached evidence files: ${attachments.map((a) => a.filename).join(', ')}`
            : rawText,
        severity: 'P2',
      });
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
      onSelectIncident(tx.incident_id);
      const detail = await getIncidentDetail(tx.incident_id);
      setIncident(detail.incident);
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
    setTurnError(null);
    try {
      await resumeIncident(incident.incident_id);
      setPaused(false);
      await loadIncidentBundle(incident.incident_id);
    } catch (err) {
      setTurnError(err instanceof Error ? err.message : 'Resume failed');
    } finally {
      setSteeringBusy(false);
    }
  };

  const handleStop = async () => {
    turnAbortRef.current?.abort();
    setSendingTurn(false);
    if (!incident) return;
    setSteeringBusy(true);
    try {
      await stopIncident(incident.incident_id);
      setPaused(false);
      await loadIncidentBundle(incident.incident_id);
    } catch (err) {
      if (!(err instanceof CauseCallApiError && err.status === 404)) {
        setTurnError(err instanceof Error ? err.message : 'Stop request failed');
      }
    } finally {
      setSteeringBusy(false);
    }
  };

  const handleDraftProposal = async () => {
    if (!incident) return;
    setTurnError(null);
    try {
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
    <div className="flex flex-col h-full bg-[#18212E] text-slate-100">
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
            Start a conversation or try a live incident to inspect verified evidence, traces, and audit receipts.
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
                No external receipts recorded yet. Receipts appear only after explicit on-screen approval and GET verification.
              </div>
            ) : (
              operations
                .flatMap((op) => op.receipts || [])
                .map((rec) => (
                  <div
                    key={rec.receipt_id}
                    className="p-3 rounded-xl bg-[#10151E] border border-[#2A3649] text-xs space-y-1"
                  >
                    <div className="font-mono font-semibold text-slate-100">
                      {rec.provider} • {rec.external_id}
                    </div>
                    <div className="text-slate-300">
                      Status: {rec.status} • GET Verified: {String(rec.verified_via_get)}
                    </div>
                    <div className="text-[11px] font-mono text-slate-400">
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
    <div className="flex flex-col h-full bg-[#18212E] text-slate-100">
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
            <p>No active incidents yet. Try a live incident or describe an issue.</p>
            <button
              type="button"
              onClick={() => {
                onSelectIncident(null);
                setMobileRailOpen(false);
              }}
              className="w-full min-h-[38px] px-3 py-1.5 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white font-semibold text-xs"
            >
              New Investigation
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
      <div className="p-2.5 border-t border-[#2A3649] space-y-1.5">
        <button
          type="button"
          onClick={() => {
            onSelectIncident(null);
            setMobileRailOpen(false);
          }}
          className="w-full min-h-[38px] px-3 py-1.5 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold"
        >
          + New Issue
        </button>
        <button
          type="button"
          onClick={onNavigateIncidents}
          className="w-full min-h-[38px] px-3 py-1.5 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
        >
          All Incidents
        </button>
      </div>
    </div>
  );

  return (
    <div className="flex-1 flex min-h-0 max-w-full overflow-x-clip">
      {/* Desktop Left Incident Rail (220px) */}
      <aside aria-label="Incident list" className="hidden lg:block w-[220px] shrink-0 border-r border-[var(--cc-border)]">
        {railContent}
      </aside>

      {/* Center Assistant-First Workspace */}
      <section aria-label="Incident workspace" className="flex-1 min-w-0 flex flex-col bg-[var(--cc-canvas)]">
        {/* Sub-header */}
        <div className="px-3 sm:px-4 py-2.5 border-b border-[var(--cc-border)] bg-[var(--cc-surface)]/80 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2 flex-wrap min-w-0">
            <button
              type="button"
              onClick={() => setMobileRailOpen(true)}
              className="lg:hidden min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[var(--cc-canvas)] border border-[var(--cc-border)] text-xs"
            >
              <ListFilter className="w-4 h-4" aria-hidden="true" />
              <span>Incidents</span>
            </button>

            {incident ? (
              <div className="flex flex-wrap items-center gap-2 min-w-0">
                <span className="font-mono text-xs font-bold text-[#818CF8]">
                  {incident.incident_id}
                </span>
                <h1 className="text-sm sm:text-base font-semibold truncate max-w-md">
                  {incident.title}
                </h1>
                <IncidentStatusBadge status={incident.status} />
                <SeverityBadge severity={incident.severity} />
                {paused && (
                  <span className="text-[11px] font-mono px-2 py-0.5 rounded bg-amber-950/90 text-amber-200 border border-[#F59E0B]/50">
                    PAUSED
                  </span>
                )}
              </div>
            ) : (
              <span className="text-xs font-medium text-[var(--cc-text-muted)]">
                Assistant Workspace
              </span>
            )}
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            {incident && (
              <>
                {!activeProposal && incident.status !== 'RESOLVED' && canMutate && (
                  <button
                    type="button"
                    onClick={handleDraftProposal}
                    className="min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold"
                  >
                    <ShieldCheck className="w-4 h-4" aria-hidden="true" />
                    <span>Draft Proposal</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={handleExportHandover}
                  className="min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
                >
                  <Download className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
                  <span>{handoverCopied ? 'Copied' : 'Handover'}</span>
                </button>
              </>
            )}

            <button
              type="button"
              onClick={() => setMobileInspectorOpen(true)}
              className="lg:hidden min-h-[40px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-200"
            >
              <FileSearch className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              <span>Evidence</span>
            </button>

            <button
              type="button"
              onClick={() => setDesktopInspectorOpen((v) => !v)}
              aria-label={
                desktopInspectorOpen ? 'Collapse evidence inspector' : 'Expand evidence inspector'
              }
              title={desktopInspectorOpen ? 'Collapse evidence inspector' : 'Open evidence & trace inspector'}
              className="hidden lg:inline-flex min-h-[40px] items-center gap-1.5 px-3 py-1.5 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium"
            >
              {desktopInspectorOpen ? (
                <PanelRightClose className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              ) : (
                <PanelRightOpen className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              )}
              <span>Inspector</span>
            </button>
          </div>
        </div>

        {/* Main Scroll Area */}
        <div className="flex-1 overflow-y-auto p-3 sm:p-5 space-y-4">
          {!incident ? (
            <div className="max-w-3xl mx-auto my-2 sm:my-6 space-y-5">
              {/* Assistant-First Landing Hero */}
              <div className="rounded-2xl border border-[#2A3649] bg-[#18212E] text-slate-100 p-5 sm:p-7 space-y-4">
                <div className="space-y-2">
                  <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-white">
                    What happened?
                  </h1>
                  <p className="text-sm text-slate-300 leading-relaxed max-w-2xl">
                    Ask CauseCall in voice or text, or attach redacted logs and snippets. Evidence is
                    verified deterministically, and remediation actions always require your explicit
                    on-screen approval.
                  </p>
                </div>

                {/* Unified Voice Bar on Landing */}
                <VoiceLiveBar
                  session={session}
                  incidentId={null}
                  pendingProposal={null}
                  voiceStatusInfo={voiceStatusInfo}
                  languageHint={languageHint}
                  onLanguageHintChange={setLanguageHint}
                  onVoiceStateChange={onVoiceStateChange}
                  onFallbackToText={(corrected) => setComposerText(corrected)}
                  onMicDenied={() => composerInputRef.current?.focus()}
                />

                {/* Try a Live Incident (Scenario A & B - purely symptom-based) */}
                <div className="space-y-2 pt-1">
                  <div className="flex items-center justify-between flex-wrap gap-2">
                    <h2 className="text-xs font-semibold uppercase tracking-wider text-slate-300 flex items-center gap-1.5">
                      <Sparkles className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
                      <span>Try a live incident</span>
                    </h2>
                    <button
                      type="button"
                      onClick={onNavigateSandbox}
                      className="text-xs text-[#818CF8] hover:underline inline-flex items-center gap-1"
                    >
                      <FlaskConical className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>Open Sandbox Controls</span>
                    </button>
                  </div>

                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
                    <button
                      type="button"
                      disabled={launchingScenario !== null || sendingTurn}
                      onClick={() => handleLaunchScenario('A')}
                      className="text-left p-3.5 rounded-xl bg-[#10151E] hover:border-[#6366F1] border border-[#2A3649] transition-colors space-y-1 disabled:opacity-50"
                    >
                      <div className="text-xs font-semibold text-[#818CF8]">
                        {launchingScenario === 'A'
                          ? 'Starting Scenario A…'
                          : 'Scenario A • Midnight transfer failure'}
                      </div>
                      <div className="text-xs text-slate-300 leading-snug">
                        Same-day ₹45,000 transfer at 00:30 IST fails with a processing window error.
                      </div>
                    </button>

                    <button
                      type="button"
                      disabled={launchingScenario !== null || sendingTurn}
                      onClick={() => handleLaunchScenario('B')}
                      className="text-left p-3.5 rounded-xl bg-[#10151E] hover:border-[#6366F1] border border-[#2A3649] transition-colors space-y-1 disabled:opacity-50"
                    >
                      <div className="text-xs font-semibold text-[#818CF8]">
                        {launchingScenario === 'B'
                          ? 'Starting Scenario B…'
                          : 'Scenario B • High-value block or fee mismatch'}
                      </div>
                      <div className="text-xs text-slate-300 leading-snug">
                        ₹1,00,000 daytime transfer fails or applies an unexpected fee.
                      </div>
                    </button>
                  </div>
                </div>

                {/* Bring Your Own Issue (Scenario C custom SANITIZED incident creator) */}
                <div className="pt-1 border-t border-[#2A3649]">
                  <button
                    type="button"
                    onClick={() => setShowCustomCreator((v) => !v)}
                    aria-expanded={showCustomCreator}
                    className="inline-flex items-center gap-2 text-xs font-semibold text-slate-200 hover:text-white py-1.5"
                  >
                    <FilePlus2 className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
                    <span>Bring your own issue</span>
                    {showCustomCreator ? (
                      <ChevronDown className="w-3.5 h-3.5" aria-hidden="true" />
                    ) : (
                      <ChevronRight className="w-3.5 h-3.5" aria-hidden="true" />
                    )}
                  </button>

                  {showCustomCreator && (
                    <form
                      onSubmit={handleCreateCustomIncident}
                      className="mt-3 p-4 rounded-xl bg-[#10151E] border border-[#2A3649] space-y-3"
                    >
                      <div className="text-[11px] text-slate-300">
                        Use synthetic or sanitized details only. Uploaded text and form inputs are automatically PII-scrubbed.
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                        <div className="sm:col-span-2">
                          <label htmlFor="custom-inc-title" className="block text-xs text-slate-300 mb-1">
                            Symptom Summary
                          </label>
                          <input
                            id="custom-inc-title"
                            type="text"
                            value={customTitle}
                            onChange={(e) => setCustomTitle(e.target.value)}
                            maxLength={200}
                            placeholder="e.g., Checkout webhook returning 502 after deploy"
                            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                            required
                          />
                        </div>
                        <div>
                          <label htmlFor="custom-inc-sev" className="block text-xs text-slate-300 mb-1">
                            Severity
                          </label>
                          <select
                            id="custom-inc-sev"
                            value={customSeverity}
                            onChange={(e) =>
                              setCustomSeverity(e.target.value as 'P1' | 'P2' | 'P3' | 'P4')
                            }
                            className="w-full min-h-[40px] px-3 py-1.5 rounded-lg bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                          >
                            <option value="P1">P1 (Critical)</option>
                            <option value="P2">P2 (High)</option>
                            <option value="P3">P3 (Medium)</option>
                            <option value="P4">P4 (Low)</option>
                          </select>
                        </div>
                      </div>
                      <div>
                        <label htmlFor="custom-inc-desc" className="block text-xs text-slate-300 mb-1">
                          Observed Symptoms &amp; Context
                        </label>
                        <textarea
                          id="custom-inc-desc"
                          rows={2}
                          value={customDescription}
                          onChange={(e) => setCustomDescription(e.target.value)}
                          maxLength={2000}
                          placeholder="Paste sanitized error messages, timestamps, or behavior..."
                          className="w-full p-2.5 rounded-lg bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
                          required
                        />
                      </div>
                      <div className="flex flex-wrap items-end justify-between gap-2">
                        <div className="flex-1 min-w-[180px]">
                          <label htmlFor="custom-inc-trace" className="block text-xs text-slate-300 mb-1">
                            Trace ID (optional)
                          </label>
                          <input
                            id="custom-inc-trace"
                            type="text"
                            value={customTraceId}
                            onChange={(e) => setCustomTraceId(e.target.value)}
                            maxLength={128}
                            placeholder="Optional trace reference"
                            className="w-full min-h-[38px] px-3 py-1 rounded-lg bg-[#18212E] border border-[#2A3649] text-xs font-mono text-slate-100"
                          />
                        </div>
                        <button
                          type="submit"
                          disabled={launchingScenario !== null || !canMutate}
                          className="min-h-[40px] inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold disabled:opacity-50"
                        >
                          <Send className="w-3.5 h-3.5" aria-hidden="true" />
                          <span>
                            {launchingScenario === 'C' ? 'Creating…' : 'Create & Investigate'}
                          </span>
                        </button>
                      </div>
                    </form>
                  )}
                </div>
              </div>
            </div>
          ) : (
            <>
              {/* Active Incident Context Banner + Steering Controls */}
              <div className="rounded-xl border border-[#2A3649] bg-[#18212E] text-slate-100 p-3.5 text-xs space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-mono text-slate-300">
                    Trace <strong className="text-slate-100">{incident.trace_id}</strong> • Bad SHA{' '}
                    <strong className="text-[#818CF8]">{incident.bad_sha.slice(0, 12)}</strong>
                    {incident.fixed_sha && (
                      <>
                        {' '}
                        • Fixed SHA{' '}
                        <strong className="text-[#22C55E]">{incident.fixed_sha.slice(0, 12)}</strong>
                      </>
                    )}
                  </span>
                  <div className="flex items-center gap-2 flex-wrap">
                    {routingDecision && (
                      <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-[#10151E] border border-[#2A3649] text-slate-200">
                        route: {routingDecision.route}
                      </span>
                    )}
                    {typeof latestMeasurements?.latency_ms === 'number' && (
                      <span className="font-mono text-[11px] px-2 py-0.5 rounded bg-[#10151E] border border-[#2A3649] text-slate-200">
                        {latestMeasurements.latency_ms}ms
                        {typeof latestMeasurements.tokens === 'number'
                          ? ` • ${latestMeasurements.tokens} tok`
                          : ''}
                      </span>
                    )}
                    {incident.policy_action && (
                      <VerificationBadge level={incident.policy_action} />
                    )}
                  </div>
                </div>

                <p className="text-slate-200 leading-relaxed">{incident.description}</p>

                {/* Human Steering Bar: Pause / Resume / Stop */}
                <div className="pt-2 border-t border-[#2A3649] flex flex-wrap items-center justify-between gap-2">
                  <span className="text-[11px] text-slate-300">
                    Human steering: guide, redirect, pause, resume, or stop active investigation.
                  </span>
                  <div className="flex items-center gap-1.5 flex-wrap">
                    {!paused ? (
                      <button
                        type="button"
                        disabled={steeringBusy || !canMutate}
                        onClick={handlePause}
                        className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[#10151E] hover:bg-slate-800 border border-[#2A3649] text-xs font-medium text-amber-200 disabled:opacity-40"
                      >
                        <Pause className="w-3.5 h-3.5" aria-hidden="true" />
                        <span>Pause</span>
                      </button>
                    ) : (
                      <button
                        type="button"
                        disabled={steeringBusy || !canMutate}
                        onClick={handleResume}
                        className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-emerald-950 hover:bg-emerald-900 border border-[#22C55E]/50 text-xs font-semibold text-emerald-200 disabled:opacity-40"
                      >
                        <Play className="w-3.5 h-3.5" aria-hidden="true" />
                        <span>Resume</span>
                      </button>
                    )}
                    <button
                      type="button"
                      disabled={steeringBusy || (!sendingTurn && !canMutate)}
                      onClick={handleStop}
                      className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-rose-950/80 hover:bg-rose-900 border border-[#EF4444]/50 text-xs font-semibold text-rose-200 disabled:opacity-40"
                    >
                      <Square className="w-3.5 h-3.5" aria-hidden="true" />
                      <span>Stop</span>
                    </button>
                  </div>
                </div>
              </div>

              {/* Backend-Driven Live Activity Feed (strictly backend events, no fake timers/bars) */}
              {liveActivityFeed.length > 0 && (
                <div className="rounded-xl border border-[#2A3649] bg-[#18212E] text-slate-100 p-3 space-y-2">
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-xs font-semibold uppercase tracking-wider text-slate-300 flex items-center gap-1.5">
                      <Activity className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
                      <span>Live Activity</span>
                    </span>
                    <button
                      type="button"
                      onClick={() => {
                        setInspectorTab('trace');
                        setDesktopInspectorOpen(true);
                      }}
                      className="text-[11px] text-[#818CF8] hover:underline"
                    >
                      Full Trace ({events.length})
                    </button>
                  </div>
                  <div className="flex flex-wrap gap-1.5">
                    {liveActivityFeed.map((evt) => {
                      const lat =
                        typeof evt.payload?.latency_ms === 'number'
                          ? ` • ${evt.payload.latency_ms}ms`
                          : '';
                      return (
                        <span
                          key={evt.event_id}
                          className="inline-flex items-center gap-1 text-[11px] font-mono px-2 py-1 rounded bg-[#10151E] border border-[#2A3649] text-slate-200"
                        >
                          <span>{formatActivityLabel(evt)}</span>
                          {lat && <span className="text-[#818CF8]">{lat}</span>}
                        </span>
                      );
                    })}
                  </div>
                </div>
              )}

              {/* Collapsible Independent Verification Card */}
              {independentVerification &&
                (independentVerification.invoked ||
                  independentVerification.status !== 'skipped') && (
                  <div className="rounded-xl border border-[#2A3649] bg-[#18212E] text-slate-100 p-3.5 space-y-2">
                    <button
                      type="button"
                      onClick={() => setVerificationExpanded((v) => !v)}
                      aria-expanded={verificationExpanded}
                      className="w-full flex items-center justify-between gap-2 text-left"
                    >
                      <div className="flex items-center gap-2 flex-wrap">
                        <ShieldCheck className="w-4 h-4 text-[#22C55E]" aria-hidden="true" />
                        <span className="text-xs font-semibold text-slate-100">
                          Independent verification
                        </span>
                        <span
                          className={`text-[11px] font-mono px-2 py-0.5 rounded border ${
                            independentVerification.status === 'agreed'
                              ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
                              : independentVerification.status === 'disputed' ||
                                  independentVerification.status === 'clarification_needed'
                                ? 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/50'
                                : 'bg-[#10151E] text-slate-300 border-[#2A3649]'
                          }`}
                        >
                          {independentVerification.status}
                        </span>
                        {typeof independentVerification.latency_ms === 'number' && (
                          <span className="text-[11px] font-mono text-slate-400">
                            {independentVerification.latency_ms}ms
                          </span>
                        )}
                      </div>
                      {verificationExpanded ? (
                        <ChevronDown className="w-4 h-4 text-slate-300" aria-hidden="true" />
                      ) : (
                        <ChevronRight className="w-4 h-4 text-slate-300" aria-hidden="true" />
                      )}
                    </button>

                    {verificationExpanded && (
                      <div className="pt-2 border-t border-[#2A3649] text-xs space-y-2">
                        {independentVerification.findings.length > 0 && (
                          <div>
                            <div className="text-[11px] font-semibold text-slate-300 mb-1">
                              Findings
                            </div>
                            <ul className="list-disc pl-4 space-y-0.5 text-slate-200">
                              {independentVerification.findings.map((f, idx) => (
                                <li key={idx}>{f}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {independentVerification.disagreements.length > 0 && (
                          <div>
                            <div className="text-[11px] font-semibold text-amber-300 mb-1">
                              Disagreements
                            </div>
                            <ul className="list-disc pl-4 space-y-0.5 text-amber-200">
                              {independentVerification.disagreements.map((d, idx) => (
                                <li key={idx}>{d}</li>
                              ))}
                            </ul>
                          </div>
                        )}
                        {independentVerification.clarification_question && (
                          <div className="p-2 rounded bg-[#10151E] border border-[#2A3649] text-slate-200">
                            <strong>Clarification:</strong>{' '}
                            {independentVerification.clarification_question}
                          </div>
                        )}
                      </div>
                    )}
                  </div>
                )}

              {/* Action Proposal & Explicit On-Screen Approval Card */}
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
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)]">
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
                  <h2 className="text-xs font-semibold uppercase tracking-wider text-[var(--cc-text-muted)]">
                    Investigation Thread
                  </h2>
                  {thread.map((msg) => (
                    <div
                      key={msg.id}
                      className={`rounded-xl p-3.5 border text-sm space-y-2 ${
                        msg.role === 'user'
                          ? 'bg-[#18212E] text-slate-100 border-[#6366F1]/50 ml-0 sm:ml-8'
                          : 'bg-[#121A26] text-slate-100 border-[#2A3649] mr-0 sm:mr-8'
                      }`}
                    >
                      <div className="flex items-center justify-between gap-2 text-xs">
                        <span className="font-mono font-semibold text-[#818CF8]">
                          {msg.role === 'user' ? 'Operator' : 'CauseCall'}{' '}
                          {msg.modality === 'voice' ? '(Voice)' : ''}
                        </span>
                        <div className="flex items-center gap-2">
                          {typeof msg.measurements?.latency_ms === 'number' && (
                            <span className="font-mono text-[11px] text-slate-400">
                              {msg.measurements.latency_ms}ms
                            </span>
                          )}
                          {msg.verificationLevel && (
                            <VerificationBadge level={msg.verificationLevel} />
                          )}
                          <span className="font-mono text-slate-400">
                            {new Date(msg.ts).toLocaleTimeString()}
                          </span>
                        </div>
                      </div>
                      <p className="text-slate-100 text-sm whitespace-pre-wrap leading-relaxed">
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
              <div ref={threadEndRef} />
            </>
          )}
        </div>

        {/* Sticky Unified Voice + Chat + Attachment Composer */}
        <div className="sticky bottom-0 z-20 border-t border-[var(--cc-border)] bg-[var(--cc-canvas)]/95 backdrop-blur px-3 sm:px-4 py-3 pb-[calc(0.75rem+env(safe-area-inset-bottom))] space-y-2.5">
          {incident && (
            <VoiceLiveBar
              session={session}
              incidentId={incident.incident_id}
              pendingProposal={activeProposal}
              voiceStatusInfo={voiceStatusInfo}
              languageHint={languageHint}
              onLanguageHintChange={setLanguageHint}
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
                loadIncidentBundle(incident.incident_id);
              }}
              onConfirmationFeedback={(fb) => {
                setVoiceFeedback(fb);
              }}
              onToolEvent={() => {
                loadIncidentBundle(incident.incident_id);
              }}
              onFallbackToText={(corrected) => setComposerText(corrected)}
              onMicDenied={() => composerInputRef.current?.focus()}
            />
          )}

          {(turnError || attachmentError) && (
            <div
              role="alert"
              className="p-2.5 rounded-lg bg-rose-950/70 border border-[#EF4444]/60 text-xs text-rose-200 flex items-center gap-2"
            >
              <AlertCircle className="w-4 h-4 text-[#EF4444] shrink-0" aria-hidden="true" />
              <span>{turnError || attachmentError}</span>
            </div>
          )}

          {/* Attached Files Strip */}
          {attachments.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5 text-xs">
              {attachments.map((att) => (
                <span
                  key={att.attachment_id}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[#18212E] border border-[#2A3649] text-slate-200"
                >
                  <Paperclip className="w-3 h-3 text-[#818CF8]" aria-hidden="true" />
                  <span className="truncate max-w-[140px]">{att.filename}</span>
                  {att.pii_masked_count > 0 && (
                    <span className="text-[10px] font-mono text-amber-300">
                      {att.pii_masked_count} PII masked
                    </span>
                  )}
                  <button
                    type="button"
                    onClick={() => removeAttachment(att.attachment_id)}
                    aria-label={`Remove ${att.filename}`}
                    className="text-slate-400 hover:text-white"
                  >
                    <X className="w-3.5 h-3.5" aria-hidden="true" />
                  </button>
                </span>
              ))}
              <span className="text-[11px] font-mono text-slate-400">
                {attachments.length}/{MAX_ATTACHMENTS} files
              </span>
            </div>
          )}

          <div className="flex flex-col sm:flex-row gap-2 items-stretch sm:items-end">
            <div className="flex-1 space-y-1.5 min-w-0">
              {incident && (
                <div className="flex flex-wrap items-center gap-2 text-xs">
                  <div className="inline-flex items-center gap-1">
                    <Compass className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
                    <label htmlFor="steering-mode-select" className="text-[var(--cc-text-muted)]">
                      Mode:
                    </label>
                    <select
                      id="steering-mode-select"
                      value={steeringMode}
                      onChange={(e) => setSteeringMode(e.target.value as 'guide' | 'redirect')}
                      className="min-h-[30px] px-2 py-0.5 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-200"
                    >
                      <option value="guide">Guide</option>
                      <option value="redirect">Redirect Hypothesis</option>
                    </select>
                  </div>

                  {artifacts.length > 0 && (
                    <div className="flex items-center gap-1.5 min-w-0">
                      <label htmlFor="artifact-context-select" className="text-[var(--cc-text-muted)] shrink-0">
                        Context:
                      </label>
                      <select
                        id="artifact-context-select"
                        value={selectedContextArtifactId}
                        onChange={(e) => setSelectedContextArtifactId(e.target.value)}
                        className="min-h-[30px] px-2 py-0.5 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-200 max-w-full"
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
                rows={2}
                value={composerText}
                onChange={(e) => setComposerText(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    handleUnifiedSubmit();
                  }
                }}
                placeholder={
                  canMutate
                    ? incident
                      ? 'Guide CauseCall, ask a follow-up, or redirect the investigation…'
                      : 'What happened? Describe a symptom or paste sanitized error logs…'
                    : 'Read-only guest mode — switch to Active session to investigate'
                }
                className="w-full p-2.5 rounded-xl bg-[#18212E] border border-[#2A3649] text-sm text-slate-100 placeholder:text-slate-400 resize-none"
              />
            </div>

            <div className="flex items-center gap-2 shrink-0">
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
                className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-2 rounded-xl bg-[#18212E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs font-medium disabled:opacity-40"
              >
                <Paperclip className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
                <span>{uploadingFile ? 'Uploading…' : 'Attach'}</span>
              </button>

              {sendingTurn ? (
                <button
                  type="button"
                  onClick={handleStop}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#DC2626] hover:bg-red-700 text-white text-xs font-semibold"
                >
                  <Square className="w-4 h-4" aria-hidden="true" />
                  <span>Stop</span>
                </button>
              ) : (
                <button
                  type="button"
                  disabled={!composerText.trim() || !canMutate || launchingScenario !== null}
                  onClick={() => handleUnifiedSubmit()}
                  className="min-h-[44px] inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold disabled:opacity-40"
                >
                  <Send className="w-4 h-4" aria-hidden="true" />
                  <span>{incident ? 'Ask CauseCall' : 'Investigate'}</span>
                </button>
              )}
            </div>
          </div>
        </div>
      </section>

      {/* Desktop Right Evidence & Audit Inspector (360px collapsible, collapsed by default) */}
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
          className="fixed inset-0 z-50 lg:hidden flex bg-black/75"
          onClick={() => setMobileRailOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Incident rail"
        >
          <div
            className="w-72 max-w-[85vw] h-full border-r border-[#2A3649] flex flex-col bg-[#18212E]"
            onClick={(e) => e.stopPropagation()}
          >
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
              <span className="text-sm font-semibold text-slate-100">
                Evidence &amp; Trace Inspector
              </span>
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
