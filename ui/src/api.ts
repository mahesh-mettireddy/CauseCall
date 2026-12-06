import {
  CanonicalEventEnvelope,
  DemoSessionInfo,
  IncidentRecord,
  IndependentVerificationSummary,
  OperationRecord,
  ProposalRecord,
  RoutingDecision,
  SandboxRegressionResult,
  SandboxTransactionResult,
  SandboxTransferRequest,
  TypedArtifact,
} from './contracts';
import {
  AuditChainEntry,
  HumanDecision,
  InvestigationCreateRequest,
  ReadinessStatus,
  ReportOutput,
  ScenarioMeta,
  SSEEvent,
  SteeringAction,
  TurnMeasurements,
  UploadedAttachment,
} from './types';

const API_BASE = '/api';
const SESSION_STORAGE_KEY = 'causecall_demo_session';

// ---------------------------------------------------------------------------
// Session & CSRF state (never persisted in localStorage)
// ---------------------------------------------------------------------------

export type SessionLifecycleState =
  | 'initializing'
  | 'active'
  | 'expiring'
  | 'renewing'
  | 'expired'
  | 'unavailable'
  | 'quota_exhausted';

let activeSession: DemoSessionInfo | null = null;
let inFlightBootstrap: Promise<DemoSessionInfo> | null = null;
let inFlightRenew: Promise<DemoSessionInfo> | null = null;
const authExpiredListeners = new Set<(reason: string) => void>();

export function onAuthExpired(listener: (reason: string) => void): () => void {
  authExpiredListeners.add(listener);
  return () => authExpiredListeners.delete(listener);
}

function notifyAuthExpired(reason: string): void {
  authExpiredListeners.forEach((fn) => {
    try {
      fn(reason);
    } catch {
      // ignore listener errors
    }
  });
}

export function getEffectiveSessionExpiryMs(session: DemoSessionInfo | null): number | null {
  if (!session) return null;
  const absMs = Date.parse(session.expires_at);
  const idleMs = session.idle_expires_at ? Date.parse(session.idle_expires_at) : absMs;
  const candidates = [absMs, idleMs].filter((n) => !Number.isNaN(n));
  if (candidates.length === 0) return null;
  return Math.min(...candidates);
}

export function getStoredSession(): DemoSessionInfo | null {
  if (activeSession) {
    const eff = getEffectiveSessionExpiryMs(activeSession);
    if (eff !== null && eff > Date.now()) {
      return activeSession;
    }
    activeSession = null;
  }
  try {
    const raw = window.sessionStorage.getItem(SESSION_STORAGE_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as DemoSessionInfo;
    if (parsed && parsed.session_id && parsed.expires_at) {
      const eff = getEffectiveSessionExpiryMs(parsed);
      if (eff !== null && eff > Date.now()) {
        activeSession = parsed;
        return parsed;
      }
      window.sessionStorage.removeItem(SESSION_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
  return null;
}

export function setStoredSession(session: DemoSessionInfo | null): void {
  activeSession = session;
  try {
    if (session) {
      window.sessionStorage.setItem(SESSION_STORAGE_KEY, JSON.stringify(session));
    } else {
      window.sessionStorage.removeItem(SESSION_STORAGE_KEY);
    }
  } catch {
    // ignore storage errors
  }
}

export class CauseCallApiError extends Error {
  status: number;
  code: string;
  traceId?: string;
  retryable: boolean;

  constructor(
    message: string,
    opts: { status: number; code?: string; traceId?: string; retryable?: boolean }
  ) {
    super(message);
    this.name = 'CauseCallApiError';
    this.status = opts.status;
    this.code = opts.code || `HTTP_${opts.status}`;
    this.traceId = opts.traceId;
    this.retryable = opts.retryable ?? (opts.status >= 500 || opts.status === 429);
  }
}

async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs = 15000
): Promise<Response> {
  const controller = new AbortController();
  const externalSignal = init.signal;
  if (externalSignal?.aborted) {
    controller.abort(externalSignal.reason ?? new DOMException('Request aborted', 'AbortError'));
  }
  const onExternalAbort = () =>
    controller.abort(externalSignal?.reason ?? new DOMException('Request aborted', 'AbortError'));
  externalSignal?.addEventListener('abort', onExternalAbort, { once: true });

  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort(new DOMException('Request timed out', 'TimeoutError'));
  }, timeoutMs);
  try {
    const session = getStoredSession();
    const headers = new Headers(init.headers || {});
    if (session?.csrf_token && !headers.has('X-CSRF-Token')) {
      headers.set('X-CSRF-Token', session.csrf_token);
    }
    if (session?.session_id && !headers.has('X-CauseCall-Session')) {
      headers.set('X-CauseCall-Session', session.session_id);
    }
    return await fetch(url, {
      ...init,
      headers,
      credentials: 'include',
      signal: controller.signal,
    });
  } catch (err) {
    if (timedOut) {
      throw new CauseCallApiError('Request timed out — please retry.', {
        status: 408,
        code: 'REQUEST_TIMEOUT',
        retryable: true,
      });
    }
    if (err instanceof DOMException && err.name === 'AbortError') {
      throw err;
    }
    if (typeof err === 'string') {
      throw new CauseCallApiError(err, { status: 0, code: 'NETWORK_ERROR', retryable: true });
    }
    throw err;
  } finally {
    window.clearTimeout(timer);
    externalSignal?.removeEventListener('abort', onExternalAbort);
  }
}

async function parseJsonOrThrow<T>(res: Response, fallbackMessage: string): Promise<T> {
  if (res.ok) {
    return (await res.json()) as T;
  }
  let body: Record<string, any> = {};
  try {
    body = (await res.json()) as Record<string, any>;
  } catch {
    body = {};
  }
  const detail =
    typeof body.detail === 'string'
      ? body.detail
      : typeof body.message === 'string'
        ? body.message
        : fallbackMessage;
  if (res.status === 401) {
    setStoredSession(null);
    notifyAuthExpired(detail || 'Session expired');
  }
  throw new CauseCallApiError(detail || fallbackMessage, {
    status: res.status,
    code: typeof body.code === 'string' ? body.code : undefined,
    traceId: typeof body.trace_id === 'string' ? body.trace_id : undefined,
    retryable: typeof body.retryable === 'boolean' ? body.retryable : undefined,
  });
}

// ---------------------------------------------------------------------------
// CauseCall Health, Readiness & Session APIs
// ---------------------------------------------------------------------------

export interface CauseCallReadiness extends ReadinessStatus {
  live_ready?: boolean;
  sandbox_ready?: boolean;
  pii_presidio_active?: boolean;
  state_backend?: string;
  state_backend_ready?: boolean;
  persistence_requested?: string;
  persistence_error?: string | null;
  defaults?: {
    target_repo?: string;
    target_jira_project?: string;
  };
  voice_live?: {
    configured: boolean;
    model: string;
    location: string;
    reason?: string | null;
  };
}

export interface VoiceLiveStatusInfo {
  native_live_configured: boolean;
  mode: string;
  model: string;
  location: string;
  state: string;
  reason?: string | null;
  audio_input_mime: string;
  audio_output_mime: string;
  audio_output_sample_rate: number;
  max_frame_bytes: number;
  default_voice_quota_seconds: number;
  supported_languages?: string[];
  synthetic_only: boolean;
  disclosure: string;
}

export async function getHealthz(signal?: AbortSignal): Promise<{ status: string }> {
  const res = await fetchWithTimeout('/healthz', { signal }, 6000);
  return parseJsonOrThrow(res, 'Health check failed');
}

export async function getReadiness(signal?: AbortSignal): Promise<CauseCallReadiness> {
  const res = await fetchWithTimeout('/readyz', { signal }, 8000);
  // /readyz may return 503 with structured dependency payload; still parse JSON cleanly!
  let data: CauseCallReadiness | null = null;
  try {
    data = (await res.json()) as CauseCallReadiness;
  } catch {
    data = null;
  }
  if (data && typeof data === 'object' && 'status' in data) {
    return data;
  }
  throw new CauseCallApiError('Failed to fetch readiness', { status: res.status });
}

export async function getVoiceLiveStatus(signal?: AbortSignal): Promise<VoiceLiveStatusInfo> {
  const res = await fetchWithTimeout(`${API_BASE}/voice/live/status`, { signal }, 8000);
  return parseJsonOrThrow(res, 'Failed to fetch native voice availability');
}

export async function createDemoSession(payload: {
  mode: 'visitor' | 'reviewer' | 'guest';
  access_code?: string;
  reviewer_label?: string;
}): Promise<DemoSessionInfo> {
  if (inFlightBootstrap && payload.mode === 'visitor' && !payload.access_code) {
    return inFlightBootstrap;
  }
  const run = (async () => {
    const defaultLabel =
      payload.mode === 'visitor' ? 'visitor' : payload.mode === 'guest' ? 'guest' : 'reviewer';
    const res = await fetchWithTimeout(
      `${API_BASE}/demo/session`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          mode: payload.mode,
          access_code: payload.access_code || undefined,
          reviewer_label: payload.reviewer_label || defaultLabel,
        }),
      },
      10000
    );
    const info = await parseJsonOrThrow<DemoSessionInfo>(res, 'Session initialization failed');
    setStoredSession(info);
    return info;
  })();
  if (payload.mode === 'visitor' && !payload.access_code) {
    inFlightBootstrap = run;
    try {
      return await run;
    } finally {
      if (inFlightBootstrap === run) inFlightBootstrap = null;
    }
  }
  return run;
}

export async function getDemoSession(signal?: AbortSignal): Promise<DemoSessionInfo> {
  const res = await fetchWithTimeout(`${API_BASE}/demo/session`, { signal }, 8000);
  const info = await parseJsonOrThrow<DemoSessionInfo>(res, 'Failed to refresh session');
  setStoredSession(info);
  return info;
}

export async function renewDemoSession(): Promise<DemoSessionInfo> {
  if (inFlightRenew) return inFlightRenew;
  const run = (async () => {
    const res = await fetchWithTimeout(
      `${API_BASE}/demo/session/renew`,
      { method: 'POST' },
      8000
    );
    const info = await parseJsonOrThrow<DemoSessionInfo>(res, 'Failed to renew session');
    setStoredSession(info);
    return info;
  })();
  inFlightRenew = run;
  try {
    return await run;
  } finally {
    if (inFlightRenew === run) inFlightRenew = null;
  }
}

// ---------------------------------------------------------------------------
// CauseCall Sandbox APIs
// ---------------------------------------------------------------------------

export async function executeSandboxTransaction(
  req: SandboxTransferRequest,
  signal?: AbortSignal
): Promise<SandboxTransactionResult> {
  const res = await fetchWithTimeout(
    `${API_BASE}/sandbox/transactions`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
      signal,
    },
    15000
  );
  return parseJsonOrThrow<SandboxTransactionResult>(res, 'Sandbox transaction execution failed');
}

export async function getSandboxRevision(signal?: AbortSignal): Promise<{
  artifact_id: 'bad' | 'fixed';
  runtime_sha: string;
  summary?: string;
  fixed_available?: boolean;
}> {
  const res = await fetchWithTimeout(`${API_BASE}/sandbox/revision`, { signal }, 8000);
  return parseJsonOrThrow(res, 'Failed to read sandbox revision');
}

export async function resetSandboxDisposable(): Promise<{ ok: boolean; message?: string }> {
  const res = await fetchWithTimeout(
    `${API_BASE}/sandbox/reset`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ confirm: true, scope: 'session' }),
    },
    10000
  );
  return parseJsonOrThrow(res, 'Failed to reset scoped sandbox data');
}

// ---------------------------------------------------------------------------
// CauseCall Incident, Turn, Event, Proposal, Operation, Verification APIs
// ---------------------------------------------------------------------------

export interface IncidentDetailBundle {
  incident: IncidentRecord;
  artifacts: TypedArtifact[];
  events: CanonicalEventEnvelope[];
  proposals: ProposalRecord[];
  operations: OperationRecord[];
  verifications: SandboxRegressionResult[];
  evidence?: Array<Record<string, any>>;
  report?: ReportOutput | null;
}

export interface TurnResponsePayload {
  turn_id: string;
  incident_id: string;
  revision: number;
  status: string;
  assistant_message: string;
  report_id?: string | null;
  proposal_id?: string | null;
  artifacts: TypedArtifact[];
  abstention_reason?: string | null;
  routing?: RoutingDecision | null;
  independent_verification?: IndependentVerificationSummary | null;
  measurements?: TurnMeasurements;
}

export async function createIncident(
  payload: {
    title: string;
    description: string;
    severity?: 'P1' | 'P2' | 'P3' | 'P4';
    trace_id?: string;
    bad_sha?: string;
    owner_team?: string;
  },
  signal?: AbortSignal
): Promise<IncidentRecord> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal,
      body: JSON.stringify({
        severity: 'P2',
        owner_team: 'team-payments',
        ...payload,
      }),
    },
    15000
  );
  return parseJsonOrThrow<IncidentRecord>(res, 'Failed to create incident');
}

export async function uploadIngestFile(
  file: File,
  signal?: AbortSignal
): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append('file', file);
  const res = await fetchWithTimeout(
    `${API_BASE}/ingest/upload`,
    {
      method: 'POST',
      body: form,
      signal,
    },
    20000
  );
  const raw = await parseJsonOrThrow<Record<string, any>>(res, `Failed to upload ${file.name}`);
  return {
    attachment_id: String(
      raw.attachment_id ||
        `att-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 7)}`
    ),
    filename: String(raw.filename || file.name),
    format: String(raw.format || 'text'),
    char_count: Number(raw.char_count || 0),
    pii_masked_count: Number(raw.pii_masked_count || 0),
    preview: String(raw.preview || ''),
    scrubbed_content: typeof raw.scrubbed_content === 'string' ? raw.scrubbed_content : undefined,
    size_bytes: file.size,
    file,
  };
}

export async function attachFilesToIncident(
  incidentId: string,
  attachments: UploadedAttachment[],
  signal?: AbortSignal
): Promise<{ attached: number; attachment_ids: string[] }> {
  const serverIds: string[] = [];
  for (const att of attachments) {
    if (!att.file) {
      serverIds.push(att.attachment_id);
      continue;
    }
    const form = new FormData();
    form.append('file', att.file);
    const res = await fetchWithTimeout(
      `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/attachments`,
      {
        method: 'POST',
        body: form,
        signal,
      },
      20000
    );
    const raw = await parseJsonOrThrow<Record<string, any>>(
      res,
      `Failed to attach ${att.filename} to incident`
    );
    const assignedId = String(raw.attachment_id || att.attachment_id);
    att.attachment_id = assignedId;
    att.file = undefined;
    serverIds.push(assignedId);
  }
  return {
    attached: serverIds.length,
    attachment_ids: serverIds,
  };
}

export async function pauseIncident(
  incidentId: string,
  signal?: AbortSignal
): Promise<{ status: string; incident_id: string }> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/pause`,
    { method: 'POST', signal },
    10000
  );
  return parseJsonOrThrow(res, 'Failed to pause investigation');
}

export async function resumeIncident(
  incidentId: string,
  signal?: AbortSignal
): Promise<{ status: string; incident_id: string }> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/resume`,
    { method: 'POST', signal },
    90000
  );
  return parseJsonOrThrow(res, 'Failed to resume investigation');
}

export async function stopIncident(
  incidentId: string,
  signal?: AbortSignal
): Promise<{ status: string; incident_id: string }> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/stop`,
    { method: 'POST', signal },
    10000
  );
  return parseJsonOrThrow(res, 'Failed to stop investigation');
}

export async function listIncidents(params?: {
  status?: string;
  severity?: string;
  limit?: number;
  signal?: AbortSignal;
}): Promise<IncidentRecord[]> {
  const qs = new URLSearchParams();
  if (params?.status && params.status !== 'ALL') qs.set('status', params.status);
  if (params?.severity && params.severity !== 'ALL') qs.set('severity', params.severity);
  if (params?.limit) qs.set('limit', String(params.limit));
  const query = qs.toString();
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents${query ? `?${query}` : ''}`,
    { signal: params?.signal },
    10000
  );
  const data = await parseJsonOrThrow<IncidentRecord[] | { incidents: IncidentRecord[] }>(
    res,
    'Failed to load incidents'
  );
  return Array.isArray(data) ? data : data.incidents || [];
}

export async function getIncidentDetail(
  incidentId: string,
  signal?: AbortSignal
): Promise<IncidentDetailBundle> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}`,
    { signal },
    18000
  );
  const raw = await parseJsonOrThrow<Record<string, any>>(res, 'Failed to load incident details');
  if (raw.incident) {
    return {
      incident: raw.incident as IncidentRecord,
      artifacts: (raw.artifacts || []) as TypedArtifact[],
      events: (raw.events || []) as CanonicalEventEnvelope[],
      proposals: (raw.proposals || []) as ProposalRecord[],
      operations: (raw.operations || []) as OperationRecord[],
      verifications: (raw.verifications || []) as SandboxRegressionResult[],
      evidence: raw.evidence || [],
      report: (raw.report as ReportOutput) || null,
    };
  }
  return {
    incident: raw as unknown as IncidentRecord,
    artifacts: [],
    events: [],
    proposals: [],
    operations: [],
    verifications: [],
    evidence: [],
    report: null,
  };
}

export async function submitIncidentTurn(
  incidentId: string,
  payload: {
    message: string;
    selected_artifact_id?: string;
    expected_revision?: number;
    client_request_id: string;
    modality?: 'text' | 'voice' | 'a2a';
    language_hint?: string;
    steering_action?: SteeringAction;
    read_only?: boolean;
    attachment_ids?: string[];
  },
  signal?: AbortSignal
): Promise<TurnResponsePayload> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/turns`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      signal,
      body: JSON.stringify({
        modality: 'text',
        ...payload,
      }),
    },
    90000
  );
  return parseJsonOrThrow<TurnResponsePayload>(res, 'Failed to process conversation turn');
}

export function subscribeIncidentEvents(
  incidentId: string,
  onEvent: (event: CanonicalEventEnvelope) => void,
  onError?: (err: unknown) => void,
  lastSeq = 0
): () => void {
  const session = getStoredSession();
  const qs = new URLSearchParams();
  qs.set('follow', 'true');
  if (lastSeq > 0) qs.set('after_seq', String(lastSeq));
  if (session?.session_id) qs.set('session_id', session.session_id);
  const url = `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/events${qs.toString() ? `?${qs.toString()}` : ''}`;

  const source = new EventSource(url, { withCredentials: true });
  let highestSeq = lastSeq;
  let rapidErrorStreak = 0;
  let lastErrorAt = 0;

  const handleRaw = (e: MessageEvent) => {
    rapidErrorStreak = 0;
    try {
      const parsed = JSON.parse(e.data) as CanonicalEventEnvelope;
      if (typeof parsed.seq === 'number') {
        if (parsed.seq <= highestSeq) return;
        highestSeq = parsed.seq;
      }
      onEvent(parsed);
    } catch {
      // skip malformed heartbeat/comment lines
    }
  };

  const eventNames = [
    'turn_started',
    'turn_paused',
    'turn_resumed',
    'turn_cancelled',
    'route_selected',
    'specialist_started',
    'independent_verification',
    'investigation_redirected',
    'transcript_partial',
    'transcript_final',
    'tool_started',
    'tool_completed',
    'tool_failed',
    'evidence_verified',
    'evidence_rejected',
    'report_ready',
    'proposal_ready',
    'proposal_invalidated',
    'decision_recorded',
    'operation_reserved',
    'action_executing',
    'effect_pending',
    'effect_verified',
    'effect_unknown',
    'effect_failed',
    'regression_started',
    'regression_completed',
    'incident_resolved',
    'incident_reopened',
    'error',
  ];
  eventNames.forEach((name) => source.addEventListener(name, handleRaw));
  source.onmessage = handleRaw;
  source.onerror = async (err) => {
    const now = Date.now();
    // Server cleanly closes SSE stream after ~25s idle heartbeats; only count rapid consecutive failures
    if (lastErrorAt > 0 && now - lastErrorAt < 8000) {
      rapidErrorStreak += 1;
    } else {
      rapidErrorStreak = 1;
    }
    lastErrorAt = now;
    try {
      const probe = await fetchWithTimeout(`${API_BASE}/incidents/${encodeURIComponent(incidentId)}`, {}, 6000);
      if (probe.status === 401) {
        source.close();
        setStoredSession(null);
        notifyAuthExpired('Session expired');
        return;
      }
    } catch {
      // keep error streak logic below
    }
    if (rapidErrorStreak >= 3 || source.readyState === EventSource.CLOSED) {
      source.close();
    }
    if (onError) onError(err);
  };

  return () => source.close();
}

export interface ProposalDiffFile {
  path: string;
  source_version: string;
  target_version: string;
  digest?: string | null;
  available: boolean;
  unified_diff: string;
  additions: number;
  deletions: number;
}

export interface ProposalDiffResponse {
  proposal_id: string;
  incident_id: string;
  incident_revision: number;
  action_revision: number;
  artifact_digest?: string | null;
  available: boolean;
  reason?: string;
  files: ProposalDiffFile[];
}

export async function getProposalDiff(
  proposalId: string,
  signal?: AbortSignal
): Promise<ProposalDiffResponse> {
  const res = await fetchWithTimeout(
    `${API_BASE}/proposals/${encodeURIComponent(proposalId)}/diff`,
    { signal },
    10000
  );
  return parseJsonOrThrow<ProposalDiffResponse>(res, 'Failed to load remediation diff');
}

export async function createProposal(
  incidentId: string,
  payload: {
    action_kind: ProposalRecord['action_kind'];
    severity: 'P1' | 'P2' | 'P3' | 'P4';
    assignee: string;
    owner_team: string;
    title: string;
    description: string;
    target_repo: string;
    target_jira_project: string;
    fixed_artifact_id?: 'fixed';
    expected_incident_revision: number;
  }
): Promise<ProposalRecord> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/proposals`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ fixed_artifact_id: 'fixed', ...payload }),
    },
    15000
  );
  return parseJsonOrThrow<ProposalRecord>(res, 'Failed to create action proposal');
}

export async function submitProposalDecision(
  proposalId: string,
  payload: {
    decision: 'approve' | 'reject' | 'edit';
    challenge_id: string;
    expected_incident_revision: number;
    expected_action_revision: number;
    expected_hash: string;
    client_request_id: string;
    confirmation_phrase?: string;
    edits?: Record<string, any>;
    reason?: string;
  }
): Promise<{ proposal: ProposalRecord; operation?: OperationRecord | null; incident?: IncidentRecord | null }> {
  const res = await fetchWithTimeout(
    `${API_BASE}/proposals/${encodeURIComponent(proposalId)}/decision`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    30000
  );
  return parseJsonOrThrow(res, 'Failed to process proposal decision');
}

export async function getOperation(operationId: string): Promise<OperationRecord> {
  const res = await fetchWithTimeout(
    `${API_BASE}/operations/${encodeURIComponent(operationId)}`,
    {},
    10000
  );
  return parseJsonOrThrow<OperationRecord>(res, 'Failed to fetch operation status');
}

export async function reconcileOperation(operationId: string): Promise<OperationRecord> {
  const res = await fetchWithTimeout(
    `${API_BASE}/operations/${encodeURIComponent(operationId)}/reconcile`,
    { method: 'POST' },
    15000
  );
  if (res.status === 404 || res.status === 405) {
    return getOperation(operationId);
  }
  return parseJsonOrThrow<OperationRecord>(res, 'Failed to reconcile operation status');
}

export async function verifyIncidentClose(
  incidentId: string,
  payload: {
    operation_id: string;
    artifact_id?: 'fixed';
    baseline_input?: SandboxTransferRequest;
    fresh_idempotency_key?: string;
    expected_incident_revision?: number;
  }
): Promise<{
  verified: boolean;
  closed: boolean;
  incident?: IncidentRecord;
  verification?: SandboxRegressionResult;
  reason?: string;
}> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/verify`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ artifact_id: 'fixed', ...payload }),
    },
    45000
  );
  return parseJsonOrThrow(res, 'Verification and close failed');
}

export interface IncidentReportExportResponse {
  report?: Record<string, any>;
  gcs_export?: {
    configured?: boolean;
    bucket?: string;
    uri?: string;
    exported?: boolean;
  } | null;
}

export async function exportIncidentReport(
  incidentId: string,
  exportGcs = true
): Promise<IncidentReportExportResponse> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/report?export_gcs=${exportGcs ? 'true' : 'false'}`,
    {},
    20000
  );
  return parseJsonOrThrow(res, 'Failed to export redacted incident report');
}

export interface ScopedAuditBundle {
  entries: AuditChainEntry[];
  chain_verification?: {
    valid: boolean;
    entries_checked: number;
    message?: string;
  };
}

export async function getIncidentAuditBundle(incidentId: string): Promise<ScopedAuditBundle> {
  const res = await fetchWithTimeout(
    `${API_BASE}/incidents/${encodeURIComponent(incidentId)}/audit`,
    {},
    10000
  );
  const raw = await parseJsonOrThrow<AuditChainEntry[] | ScopedAuditBundle>(
    res,
    'Failed to fetch incident audit log'
  );
  if (Array.isArray(raw)) {
    return { entries: raw };
  }
  return {
    entries: raw.entries || [],
    chain_verification: raw.chain_verification,
  };
}

export async function getIncidentAudit(incidentId: string): Promise<AuditChainEntry[]> {
  const bundle = await getIncidentAuditBundle(incidentId);
  return bundle.entries;
}

// ---------------------------------------------------------------------------
// Investigation & Connector Compatibility Exports
// ---------------------------------------------------------------------------

export async function getScenarios(): Promise<ScenarioMeta[]> {
  const res = await fetchWithTimeout(`${API_BASE}/scenarios`);
  if (!res.ok) throw new Error('Failed to load scenarios');
  return res.json();
}

export async function getProfile(): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/profile`);
  if (!res.ok) throw new Error('Failed to load profile');
  return res.json();
}

export async function getEvalResults(): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/eval/results`);
  if (!res.ok) throw new Error('Failed to load eval results');
  return res.json();
}

export async function runEvaluationSuite(
  executionMode: 'live_evaluation' | 'replay_evaluation' = 'live_evaluation'
): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(
    `${API_BASE}/eval/run?execution_mode=${encodeURIComponent(executionMode)}`,
    { method: 'POST' },
    30000
  );
  if (!res.ok) throw new Error('Failed to run evaluation benchmark');
  return res.json();
}

export async function verifyAudit(): Promise<{ valid: boolean; entries_checked: number; message: string }> {
  const res = await fetchWithTimeout(`${API_BASE}/audit/verify`);
  return parseJsonOrThrow(res, 'Failed to verify audit chain');
}

export async function getAuditChain(investigationId?: string): Promise<AuditChainEntry[]> {
  const url = investigationId
    ? `${API_BASE}/audit/chain?investigation_id=${encodeURIComponent(investigationId)}`
    : `${API_BASE}/audit/chain`;
  const res = await fetchWithTimeout(url);
  return parseJsonOrThrow(res, 'Failed to fetch audit chain');
}

export async function startInvestigation(req: InvestigationCreateRequest): Promise<string> {
  const res = await fetchWithTimeout(`${API_BASE}/investigations`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) throw new Error('Failed to start investigation');
  const data = await res.json();
  return data.id;
}

export async function getInvestigationReport(id: string): Promise<ReportOutput> {
  const res = await fetchWithTimeout(`${API_BASE}/investigations/${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error('Investigation not found or not ready');
  return res.json();
}

export async function submitDecision(id: string, decision: HumanDecision): Promise<ReportOutput> {
  const res = await fetchWithTimeout(`${API_BASE}/investigations/${encodeURIComponent(id)}/decision`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(decision),
  });
  if (!res.ok) throw new Error('Failed to submit decision');
  return res.json();
}

export async function getConnectorsStatus(): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/connectors/status`);
  if (!res.ok) throw new Error('Failed to fetch connectors status');
  return res.json();
}

export async function syncLiveRepo(commitMessage?: string): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/live/sync`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(commitMessage ? { commit_message: commitMessage } : {}),
  });
  if (!res.ok) throw new Error('Failed to sync live repository');
  return res.json();
}

export async function getLiveEditableFiles(): Promise<{
  files: Array<{ path: string; label: string; content: string }>;
  git_workspace: Record<string, any>;
}> {
  const res = await fetchWithTimeout(`${API_BASE}/live/files`);
  if (!res.ok) throw new Error('Failed to load live editable files');
  return res.json();
}

export async function commitLiveFileEdit(payload: {
  path: string;
  content: string;
  commit_message?: string;
}): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/live/commit`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || 'Failed to commit live code edit');
  }
  return res.json();
}

export async function resetLiveRepo(): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/live/reset`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ restore_demo_app_files: true }),
  });
  if (!res.ok) throw new Error('Failed to reset live repository');
  return res.json();
}

export async function triggerLiveTransaction(payload: {
  amount?: number;
  transfer_type?: string;
  tier?: string;
  simulate_utc_hour?: number;
}): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/live/trigger`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error('Failed to execute live transaction');
  return res.json();
}

export async function getA2AAgentCard(): Promise<Record<string, any>> {
  const res = await fetchWithTimeout(`${API_BASE}/a2a/agent-card`);
  if (!res.ok) throw new Error('Failed to fetch A2A Agent Card');
  return res.json();
}

export async function sendA2ATask(text: string, scenarioId = 'LIVE'): Promise<Record<string, any>> {
  const res = await fetchWithTimeout('/a2a/tasks/send', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      jsonrpc: '2.0',
      id: `a2a-${Date.now()}`,
      method: 'tasks/send',
      params: {
        id: `task-${Date.now()}`,
        scenario_id: scenarioId,
        message: {
          role: 'user',
          parts: [{ type: 'text', text }],
        },
      },
    }),
  });
  if (!res.ok) throw new Error('Failed to send A2A task');
  return res.json();
}

export async function getLiveIssues(): Promise<Array<Record<string, any>>> {
  const res = await fetchWithTimeout(`${API_BASE}/live/issues`);
  if (!res.ok) throw new Error('Failed to fetch live issues');
  return res.json();
}

export function subscribeToEvents(
  investigationId: string,
  onEvent: (event: SSEEvent) => void,
  onComplete: () => void,
  onError?: (err: unknown) => void
): () => void {
  const source = new EventSource(`${API_BASE}/investigations/${encodeURIComponent(investigationId)}/events`);
  let lastSeq = 0;
  let finished = false;
  let completionTimer: number | undefined;

  const handleMessage = (e: MessageEvent) => {
    try {
      const parsed = JSON.parse(e.data) as SSEEvent;
      if (typeof parsed.seq === 'number' && parsed.seq <= lastSeq) return;
      if (typeof parsed.seq === 'number') lastSeq = parsed.seq;
      onEvent(parsed);
      if (['awaiting_approval', 'policy_halted', 'error'].includes(parsed.type)) {
        finished = true;
        completionTimer = window.setTimeout(() => {
          source.close();
          onComplete();
        }, 250);
      }
    } catch (err) {
      console.error('Error parsing SSE event', err);
    }
  };

  const eventTypes = [
    'masking_done', 'plan_created', 'agent_skipped', 'tool_started',
    'tool_finished', 'card_added', 'verifier_result', 'contradiction_found',
    'hypothesis_update', 'trust_update', 'abstain', 'report_ready',
    'awaiting_approval', 'awaiting_human', 'decision', 'write_back_done',
    'replay_fallback', 'tool_budget_rejected', 'adk_orchestration',
    'policy_halted', 'writeback_blocked', 'conclusion_withdrawn', 'error',
  ];
  eventTypes.forEach((eventType) => source.addEventListener(eventType, handleMessage));
  source.onmessage = handleMessage;

  source.onerror = (err) => {
    if (finished) {
      source.close();
      onComplete();
      return;
    }
    if (onError) onError(err);
  };

  return () => {
    if (completionTimer !== undefined) window.clearTimeout(completionTimer);
    source.close();
  };
}

export interface TelemetrySummary {
  total_investigations: number;
  avg_latency_ms: number;
  escalation_pct: number;
  avg_time_saved_min: number;
  total_cost_usd: number;
  avg_roi_time_saved_min: number;
}

export async function getTelemetry(): Promise<{
  summary: TelemetrySummary;
  recent_snapshots: Record<string, unknown>[];
}> {
  const res = await fetchWithTimeout(`${API_BASE}/metrics/telemetry`);
  if (!res.ok) throw new Error('Failed to fetch telemetry');
  return res.json();
}

export async function getRoiMetrics(): Promise<Record<string, unknown>> {
  const res = await fetchWithTimeout(`${API_BASE}/metrics/roi`);
  if (!res.ok) throw new Error('Failed to fetch ROI metrics');
  return res.json();
}
