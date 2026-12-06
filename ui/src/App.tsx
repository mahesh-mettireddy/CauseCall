import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { DemoSessionInfo, IncidentRecord, VoiceState } from './contracts';
import {
  CauseCallApiError,
  CauseCallReadiness,
  createDemoSession,
  getDemoSession,
  getEffectiveSessionExpiryMs,
  getReadiness,
  getStoredSession,
  getVoiceLiveStatus,
  listIncidents,
  onAuthExpired,
  renewDemoSession,
  SessionLifecycleState,
  setStoredSession,
  VoiceLiveStatusInfo,
} from './api';
import { WorkspaceScreen } from './screens/WorkspaceScreen';
import { IncidentsScreen } from './screens/IncidentsScreen';
import { SandboxScreen } from './screens/SandboxScreen';
import { AuditDrawer } from './components/AuditDrawer';
import { ReviewerSessionModal } from './components/ReviewerSessionModal';
import {
  Clock,
  FlaskConical,
  KeyRound,
  Layers,
  ListChecks,
  Menu,
  MessageSquare,
  Moon,
  Sun,
  X,
} from 'lucide-react';

type AppView = 'workspace' | 'incidents' | 'sandbox';

function formatRemainingCountdown(ms: number | null): string | null {
  if (ms === null) return null;
  if (ms <= 0) return '0m';
  const totalSec = Math.ceil(ms / 1000);
  if (totalSec < 60) return `${totalSec}s`;
  const mins = Math.ceil(ms / 60000);
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    const rem = mins % 60;
    return `${hrs}h${rem > 0 ? ` ${rem}m` : ''}`;
  }
  return `${mins}m`;
}

function readUrlState(): { view: AppView; incidentId: string | null } {
  try {
    const sp = new URLSearchParams(window.location.search);
    const rawView = sp.get('view');
    const view: AppView =
      rawView === 'incidents' || rawView === 'sandbox' ? rawView : 'workspace';
    const inc = sp.get('incident')?.trim() || null;
    return { view, incidentId: inc };
  } catch {
    return { view: 'workspace', incidentId: null };
  }
}

export default function App() {
  const initialUrl = useMemo(() => readUrlState(), []);
  const [activeView, setActiveView] = useState<AppView>(initialUrl.view);
  const [selectedIncidentId, setSelectedIncidentId] = useState<string | null>(initialUrl.incidentId);
  const [session, setSession] = useState<DemoSessionInfo | null>(() => getStoredSession());
  const [sessionState, setSessionState] = useState<SessionLifecycleState>(() =>
    getStoredSession() ? 'initializing' : 'initializing'
  );
  const [sessionNotice, setSessionNotice] = useState<string | null>(null);
  const [nowMs, setNowMs] = useState<number>(() => Date.now());
  const [incidents, setIncidents] = useState<IncidentRecord[]>([]);
  const [incidentsLoading, setIncidentsLoading] = useState(false);
  const [readiness, setReadiness] = useState<CauseCallReadiness | null>(null);
  const [readinessError, setReadinessError] = useState(false);
  const [voiceStatusInfo, setVoiceStatusInfo] = useState<VoiceLiveStatusInfo | null>(null);
  const [liveVoiceState, setLiveVoiceState] = useState<VoiceState>('ready');
  const [liveNativeActive, setLiveNativeActive] = useState(false);
  const [isAuditOpen, setIsAuditOpen] = useState(false);
  const [auditIncidentId, setAuditIncidentId] = useState<string | undefined>(undefined);
  const [isSessionModalOpen, setIsSessionModalOpen] = useState(false);
  const [sessionModalErr, setSessionModalErr] = useState<string | null>(null);
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [lightTheme, setLightTheme] = useState(false);
  const lastActivityAtRef = useRef<number>(Date.now());
  const lastRenewAttemptRef = useRef<number>(0);
  const [workspaceFocusTick, setWorkspaceFocusTick] = useState(0);
  const bootstrappedRef = useRef(false);

  const refreshSystemStatus = useCallback(async () => {
    setReadinessError(false);
    try {
      const [r, v] = await Promise.all([
        getReadiness().catch(() => null),
        getVoiceLiveStatus().catch(() => null),
      ]);
      if (r) {
        setReadiness(r);
      } else {
        setReadinessError(true);
      }
      if (v) {
        setVoiceStatusInfo(v);
      }
    } catch {
      setReadinessError(true);
    }
  }, []);

  const refreshIncidents = useCallback(async () => {
    if (!getStoredSession()) return;
    setIncidentsLoading(true);
    try {
      const items = await listIncidents({ limit: 100 });
      setIncidents(items);
    } catch (err) {
      if (err instanceof CauseCallApiError && err.status === 401) {
        return;
      }
      throw err;
    } finally {
      setIncidentsLoading(false);
    }
  }, []);

  const refreshSession = useCallback(async () => {
    try {
      const next = await getDemoSession();
      setSession(next);
      setSessionState(next.role !== 'guest_readonly' && next.quota_turns_remaining <= 0 ? 'quota_exhausted' : 'active');
      setSessionNotice(null);
    } catch (err) {
      if (err instanceof CauseCallApiError && err.status === 401) {
        setSession(null);
        setSessionState('expired');
        setSessionNotice(err.message || 'Session expired. Start a new session to continue.');
      } else if (err instanceof CauseCallApiError && err.status === 429) {
        setSessionState('quota_exhausted');
      }
    }
  }, []);

  const startFreshVisitorSession = useCallback(async () => {
    setSessionState('initializing');
    setSessionNotice(null);
    setSessionModalErr(null);
    try {
      const visitorSession = await createDemoSession({
        mode: 'visitor',
        reviewer_label: 'visitor',
      });
      setSession(visitorSession);
      setSessionState(visitorSession.role !== 'guest_readonly' && visitorSession.quota_turns_remaining <= 0 ? 'quota_exhausted' : 'active');
      setSelectedIncidentId(null);
      setIncidents([]);
      await refreshIncidents().catch(() => {});
    } catch (err) {
      if (err instanceof CauseCallApiError && err.status === 429) {
        setSessionState('quota_exhausted');
        setSessionNotice(err.message);
      } else {
        setSessionState('unavailable');
        setSessionModalErr(err instanceof Error ? err.message : 'Unable to start session');
      }
    }
  }, [refreshIncidents]);

  useEffect(() => {
    refreshSystemStatus();
  }, [refreshSystemStatus]);

  // Listen for 401 auth expiration globally without silently replacing the tenant
  useEffect(() => {
    return onAuthExpired((reason) => {
      setSession(null);
      setSessionState('expired');
      setSessionNotice(reason || 'Session expired. Start a new session to continue.');
    });
  }, []);

  // Track genuine user activity for bounded idle renewal
  useEffect(() => {
    const bump = () => {
      lastActivityAtRef.current = Date.now();
    };
    window.addEventListener('pointerdown', bump, { passive: true });
    window.addEventListener('keydown', bump, { passive: true });
    return () => {
      window.removeEventListener('pointerdown', bump);
      window.removeEventListener('keydown', bump);
    };
  }, []);

  // Authoritative session bootstrap & validation (validates cached/cookie session before treating as active)
  useEffect(() => {
    if (bootstrappedRef.current) return;
    bootstrappedRef.current = true;
    let cancelled = false;
    let completed = false;
    (async () => {
      if (getStoredSession()) {
        try {
          const existing = await getDemoSession();
          completed = true;
          if (!cancelled) {
            setSession(existing);
            setSessionState(existing.role !== 'guest_readonly' && existing.quota_turns_remaining <= 0 ? 'quota_exhausted' : 'active');
            setSessionNotice(null);
          }
          return;
        } catch {
          // No valid existing signed cookie session; bootstrap a fresh visitor session cleanly
          setStoredSession(null);
        }
      }
      try {
        const visitorSession = await createDemoSession({
          mode: 'visitor',
          reviewer_label: 'visitor',
        });
        completed = true;
        if (!cancelled) {
          setSession(visitorSession);
          setSessionState(visitorSession.role !== 'guest_readonly' && visitorSession.quota_turns_remaining <= 0 ? 'quota_exhausted' : 'active');
          setSessionNotice(null);
        }
        return;
      } catch (err) {
        completed = true;
        if (!cancelled) {
          if (err instanceof CauseCallApiError && err.status === 429) {
            setSessionState('quota_exhausted');
            setSessionNotice(err.message);
          } else {
            setSessionState('unavailable');
            setSessionModalErr(err instanceof Error ? err.message : 'Session initialization failed');
          }
        }
      }
    })();
    return () => {
      cancelled = true;
      if (!completed) {
        bootstrappedRef.current = false;
      }
    };
  }, []);

  // Load shared incident list whenever authenticated session ID changes
  useEffect(() => {
    if (session?.session_id && sessionState === 'active') {
      refreshIncidents().catch(() => {});
    }
  }, [session?.session_id, sessionState, refreshIncidents]);

  // URL query sync (?view=...&incident=...) + browser Back/Forward support
  useEffect(() => {
    const sp = new URLSearchParams(window.location.search);
    sp.set('view', activeView);
    if (selectedIncidentId) {
      sp.set('incident', selectedIncidentId);
    } else {
      sp.delete('incident');
    }
    const nextSearch = `?${sp.toString()}`;
    if (window.location.search !== nextSearch) {
      window.history.pushState({ view: activeView, incidentId: selectedIncidentId }, '', nextSearch);
    }
  }, [activeView, selectedIncidentId]);

  useEffect(() => {
    const onPop = () => {
      const next = readUrlState();
      setActiveView(next.view);
      setSelectedIncidentId(next.incidentId);
    };
    window.addEventListener('popstate', onPop);
    return () => window.removeEventListener('popstate', onPop);
  }, []);

  // Live 5s countdown ticker + bounded authenticated idle renewal while active
  useEffect(() => {
    const timer = window.setInterval(() => {
      const now = Date.now();
      setNowMs(now);
      if (!session) return;
      const effMs = getEffectiveSessionExpiryMs(session);
      if (effMs === null) return;
      const remaining = effMs - now;
      const absRemaining = Date.parse(session.expires_at) - now;
      if (remaining <= 0) {
        setStoredSession(null);
        setSession(null);
        setSessionState('expired');
        setSessionNotice('Your session expired. Start a new session to continue.');
        return;
      }
      if (remaining <= 90_000) {
        const recentlyActive = now - lastActivityAtRef.current < 120_000 || liveNativeActive;
        const canExtendWindow = effMs < Date.parse(session.expires_at);
        if (
          recentlyActive &&
          canExtendWindow &&
          absRemaining > 15_000 &&
          sessionState !== 'renewing' &&
          sessionState !== 'quota_exhausted' &&
          now - lastRenewAttemptRef.current >= 30_000
        ) {
          lastRenewAttemptRef.current = now;
          setSessionState('renewing');
          renewDemoSession()
            .then((renewed) => {
              setSession(renewed);
              setSessionState(renewed.role !== 'guest_readonly' && renewed.quota_turns_remaining <= 0 ? 'quota_exhausted' : 'active');
            })
            .catch(() => {
              setSessionState((prev) => (prev === 'quota_exhausted' ? 'quota_exhausted' : 'expiring'));
            });
        } else if (sessionState === 'active') {
          setSessionState('expiring');
        }
      }
    }, 5000);
    return () => window.clearInterval(timer);
  }, [session, sessionState, liveNativeActive]);

  useEffect(() => {
    const root = document.documentElement;
    if (lightTheme) {
      root.classList.add('light');
      root.classList.remove('dark');
    } else {
      root.classList.add('dark');
      root.classList.remove('light');
    }
  }, [lightTheme]);

  const effectiveBackend = readiness?.state_backend || readiness?.persistence;
  const persistenceLabel = readiness
    ? effectiveBackend === 'firestore'
      ? 'Firestore'
      : 'Local SQLite'
    : readinessError
      ? 'Backend Offline'
      : 'Checking Store…';

  const isNativeLiveAvailable = Boolean(
    liveNativeActive || voiceStatusInfo?.native_live_configured || readiness?.voice_live?.configured
  );
  const voiceModeLabel =
    liveNativeActive
      ? `Native Live (${liveVoiceState})`
      : voiceStatusInfo && !voiceStatusInfo.native_live_configured
        ? 'Text Fallback'
        : isNativeLiveAvailable
          ? 'Native Live Ready'
          : 'Text Fallback';

  const effectiveExpiryMs = useMemo(() => getEffectiveSessionExpiryMs(session), [session]);

  const sessionPillText = useMemo(() => {
    if (sessionState === 'initializing' && !session) return 'Initializing…';
    if (sessionState === 'expired') return 'Session Expired';
    if (sessionState === 'quota_exhausted') return 'Quota Exhausted';
    if (sessionState === 'unavailable') return 'Unavailable';
    if (!session) return 'Session';
    const roleLabel =
      sessionState === 'renewing'
        ? 'Renewing…'
        : sessionState === 'expiring'
          ? 'Expiring'
          : session.role === 'reviewer'
            ? 'Reviewer'
            : session.role === 'visitor'
              ? 'Active'
              : 'Guest';
    const rem = formatRemainingCountdown(effectiveExpiryMs !== null ? effectiveExpiryMs - nowMs : null);
    const budget =
      typeof session.tool_calls_limit === 'number'
        ? `${session.tool_calls_used ?? 0}/${session.tool_calls_limit} tools`
        : `${session.quota_turns_remaining} turns`;
    return rem ? `${roleLabel} • ${rem} • ${budget}` : `${roleLabel} • ${budget}`;
  }, [session, sessionState, effectiveExpiryMs, nowMs]);

  const openIncidentInWorkspace = (incidentId: string) => {
    setSelectedIncidentId(incidentId);
    setWorkspaceFocusTick((t) => t + 1);
    setActiveView('workspace');
  };

  const openAudit = useCallback((incId?: string) => {
    setAuditIncidentId(incId || selectedIncidentId || undefined);
    setIsAuditOpen(true);
  }, [selectedIncidentId]);

  const closeAudit = useCallback(() => {
    setIsAuditOpen(false);
  }, []);

  const navItems: Array<{
    id: AppView;
    label: string;
    Icon: React.ComponentType<{ className?: string }>;
  }> = [
    { id: 'workspace', label: 'Workspace', Icon: MessageSquare },
    { id: 'incidents', label: 'Incidents', Icon: ListChecks },
    { id: 'sandbox', label: 'Sandbox', Icon: FlaskConical },
  ];

  return (
    <div className="h-[100dvh] flex flex-col bg-[var(--cc-canvas)] text-[var(--cc-text)] overflow-hidden">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:px-4 focus:py-2 focus:rounded-lg focus:bg-[var(--cc-accent)] focus:text-white focus:font-semibold"
      >
        Skip to main content
      </a>

      {/* Precision Navigation Header */}
      <header
        className="sticky top-0 z-40 border-b border-[var(--cc-border)] backdrop-blur-md"
        style={{ backgroundColor: 'var(--cc-canvas-glass)' }}
      >
        <div className="max-w-[1600px] mx-auto px-3 sm:px-5 lg:px-6 h-14 flex items-center justify-between gap-2 lg:gap-3">
          {/* Brand + Mobile Menu Button */}
          <div className="flex items-center gap-2 lg:gap-2.5 shrink-0">
            <button
              type="button"
              onClick={() => setMobileNavOpen(true)}
              aria-label="Open navigation menu"
              className="md:hidden min-w-[40px] min-h-[40px] flex items-center justify-center rounded-lg bg-[var(--cc-surface)] border border-[var(--cc-border)] text-[var(--cc-text)]"
            >
              <Menu className="w-5 h-5" aria-hidden="true" />
            </button>

            <button
              type="button"
              onClick={() => {
                setSelectedIncidentId(null);
                setActiveView('workspace');
              }}
              className="flex items-center gap-2.5 text-left rounded-lg focus-visible:outline-none"
            >
              <div className="w-8 h-8 rounded-lg bg-[var(--cc-accent)] flex items-center justify-center text-white shrink-0">
                <Layers className="w-4 h-4" aria-hidden="true" />
              </div>
              <div className="min-w-0">
                <span className="font-semibold text-base tracking-tight block leading-none text-[var(--cc-text)]">
                  CauseCall
                </span>
              </div>
            </button>
          </div>

          {/* Primary Three-View Navigation Tabs */}
          <nav
            role="tablist"
            aria-label="Primary sections"
            className="hidden md:flex shrink-0 items-center gap-1 p-1 rounded-xl bg-[var(--cc-surface)] border border-[var(--cc-border)]"
          >
            {navItems.map(({ id, label, Icon }) => {
              const active = activeView === id;
              return (
                <button
                  key={id}
                  role="tab"
                  type="button"
                  aria-selected={active}
                  onClick={() => setActiveView(id)}
                  className={`min-h-[34px] inline-flex items-center gap-1.5 px-3.5 py-1 rounded-lg text-xs font-medium transition-colors whitespace-nowrap ${
                    active
                      ? 'bg-[var(--cc-accent)] text-white shadow-[var(--cc-shadow-sm)]'
                      : 'text-[var(--cc-text-muted)] hover:text-[var(--cc-text)] hover:bg-[var(--cc-surface-alt)]'
                  }`}
                >
                  <Icon className="w-3.5 h-3.5" aria-hidden="true" />
                  <span>{label}</span>
                </button>
              );
            })}
          </nav>

          {/* Compact Session Budget Pill + Theme Toggle */}
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={() => setIsSessionModalOpen(true)}
              title="Manage session, budgets, and diagnostics"
              className="min-h-[38px] inline-flex items-center gap-1.5 px-2.5 lg:px-3 py-1 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs font-medium text-[var(--cc-text)] whitespace-nowrap"
            >
              {session ? (
                <Clock className="w-3.5 h-3.5 text-[var(--cc-accent-fg)] shrink-0" aria-hidden="true" />
              ) : (
                <KeyRound className="w-3.5 h-3.5 text-[var(--cc-accent-fg)] shrink-0" aria-hidden="true" />
              )}
              <span className="hidden sm:inline font-mono text-[11px]">{sessionPillText}</span>
              <span className="sm:hidden font-mono text-[11px]">
                {session ? (session.role === 'guest_readonly' ? 'Guest' : 'Active') : 'Session'}
              </span>
            </button>

            <button
              type="button"
              onClick={() => setLightTheme((v) => !v)}
              aria-label={lightTheme ? 'Switch to dark theme' : 'Switch to light theme'}
              className="min-w-[38px] min-h-[38px] inline-flex items-center justify-center rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)]"
            >
              {lightTheme ? <Moon className="w-4 h-4" aria-hidden="true" /> : <Sun className="w-4 h-4" aria-hidden="true" />}
            </button>
          </div>
        </div>
      </header>

      {/* Explicit Session Expired / Quota Banner (never silently swaps tenant) */}
      {(sessionState === 'expired' || sessionState === 'quota_exhausted' || sessionState === 'unavailable') && (
        <div
          role="alert"
          className="border-b border-[var(--cc-warning-border)] bg-[var(--cc-warning-soft)] px-4 py-2.5 text-xs text-[var(--cc-warning-fg)]"
        >
          <div className="max-w-[1600px] mx-auto flex flex-wrap items-center justify-between gap-2">
            <span>
              <strong>
                {sessionState === 'expired'
                  ? 'Session Expired:'
                  : sessionState === 'quota_exhausted'
                    ? 'Session Quota Exhausted:'
                    : 'Session Unavailable:'}
              </strong>{' '}
              {sessionNotice || 'Your previous session is no longer active.'}
            </span>
            <button
              type="button"
              onClick={startFreshVisitorSession}
              className="px-3 py-1.5 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold text-xs"
            >
              Start New Session
            </button>
          </div>
        </div>
      )}

      {/* Main Three-View Body */}
      <main id="main-content" className="flex-1 flex flex-col min-h-0 overflow-hidden">
        <div className={activeView === 'workspace' ? 'flex-1 flex flex-col min-h-0' : 'hidden'}>
          <WorkspaceScreen
            session={session}
            sessionState={sessionState}
            sharedIncidents={incidents}
            sharedIncidentsLoading={incidentsLoading}
            onRefreshIncidents={refreshIncidents}
            selectedIncidentId={selectedIncidentId}
            workspaceFocusTick={workspaceFocusTick}
            voiceStatusInfo={voiceStatusInfo}
            defaultTargetRepo={readiness?.defaults?.target_repo}
            defaultJiraProject={readiness?.defaults?.target_jira_project}
            onSelectIncident={setSelectedIncidentId}
            onNavigateSandbox={() => setActiveView('sandbox')}
            onNavigateIncidents={() => setActiveView('incidents')}
            onOpenAuditDrawer={(id) => openAudit(id)}
            onOpenSessionModal={() => setIsSessionModalOpen(true)}
            onRefreshSession={refreshSession}
            onVoiceStateChange={(st, native) => {
              setLiveVoiceState(st);
              setLiveNativeActive(native);
            }}
          />
        </div>

        {activeView === 'incidents' && (
          <div className="flex-1 min-h-0 overflow-y-auto">
            <IncidentsScreen
              session={session}
              sharedIncidents={incidents}
              sharedLoading={incidentsLoading}
              onRefreshIncidents={refreshIncidents}
              onOpenIncident={openIncidentInWorkspace}
              onNavigateSandbox={() => setActiveView('sandbox')}
            />
          </div>
        )}

        {activeView === 'sandbox' && (
          <div className="flex-1 min-h-0 overflow-y-auto">
            <SandboxScreen
              session={session}
              onIncidentsChanged={refreshIncidents}
              onInvestigateIncident={openIncidentInWorkspace}
              onOpenSessionModal={() => setIsSessionModalOpen(true)}
            />
          </div>
        )}
      </main>

      {/* Mobile Navigation Drawer */}
      {mobileNavOpen && (
        <div
          className="fixed inset-0 z-50 md:hidden flex bg-[var(--cc-backdrop)] backdrop-blur-sm"
          onClick={() => setMobileNavOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Mobile navigation"
        >
          <div
            className="w-72 max-w-[85vw] h-full bg-[var(--cc-surface)] text-[var(--cc-text)] border-r border-[var(--cc-border)] p-4 flex flex-col gap-3"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-[var(--cc-border)] pb-3">
              <span className="font-semibold text-base text-[var(--cc-text)]">CauseCall</span>
              <button
                type="button"
                onClick={() => setMobileNavOpen(false)}
                aria-label="Close navigation menu"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:bg-[var(--cc-surface-alt)]"
              >
                <X className="w-5 h-5" aria-hidden="true" />
              </button>
            </div>
            <div className="flex flex-col gap-1.5">
              {navItems.map(({ id, label, Icon }) => {
                const active = activeView === id;
                return (
                  <button
                    key={id}
                    type="button"
                    onClick={() => {
                      setActiveView(id);
                      setMobileNavOpen(false);
                    }}
                    className={`min-h-[44px] flex items-center gap-2.5 px-3 py-2 rounded-xl text-sm font-medium ${
                      active
                        ? 'bg-[var(--cc-accent)] text-white font-semibold'
                        : 'text-[var(--cc-text-secondary)] hover:bg-[var(--cc-surface-alt)]'
                    }`}
                  >
                    <Icon className="w-4 h-4" aria-hidden="true" />
                    <span>{label}</span>
                  </button>
                );
              })}
            </div>
            <div className="mt-auto pt-3 border-t border-[var(--cc-border)] space-y-2">
              <button
                type="button"
                onClick={() => {
                  setMobileNavOpen(false);
                  setIsSessionModalOpen(true);
                }}
                className="w-full min-h-[42px] px-3 py-1.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs font-medium text-[var(--cc-text)] text-left"
              >
                Session &amp; Diagnostics
              </button>
            </div>
          </div>
        </div>
      )}

      <AuditDrawer
        isOpen={isAuditOpen}
        onClose={closeAudit}
        incidentId={auditIncidentId}
      />

      <ReviewerSessionModal
        isOpen={isSessionModalOpen}
        session={session}
        sessionState={sessionState}
        initialError={sessionModalErr}
        persistenceLabel={persistenceLabel}
        voiceModeLabel={voiceModeLabel}
        voiceModelLabel={voiceStatusInfo?.model}
        onOpenAudit={() => openAudit()}
        onClose={() => setIsSessionModalOpen(false)}
        onSessionUpdated={(next) => {
          const tenantChanged =
            next.tenant_id !== session?.tenant_id || next.session_id !== session?.session_id;
          setSession(next);
          setSessionState(next.role !== 'guest_readonly' && next.quota_turns_remaining <= 0 ? 'quota_exhausted' : 'active');
          setSessionNotice(null);
          setSessionModalErr(null);
          if (tenantChanged) {
            setSelectedIncidentId(null);
            setIncidents([]);
          }
        }}
      />
    </div>
  );
}
