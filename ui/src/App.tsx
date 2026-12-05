import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { DemoSessionInfo, VoiceState } from './contracts';
import {
  CauseCallApiError,
  CauseCallReadiness,
  createDemoSession,
  getDemoSession,
  getReadiness,
  getStoredSession,
  getVoiceLiveStatus,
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

function formatRemainingMinutes(iso?: string | null): string | null {
  if (!iso) return null;
  const diffMs = Date.parse(iso) - Date.now();
  if (Number.isNaN(diffMs) || diffMs <= 0) return '0m';
  const mins = Math.ceil(diffMs / 60000);
  if (mins >= 60) {
    const hrs = Math.floor(mins / 60);
    const rem = mins % 60;
    return `${hrs}h${rem > 0 ? ` ${rem}m` : ''}`;
  }
  return `${mins}m`;
}

export default function App() {
  const [activeView, setActiveView] = useState<AppView>('workspace');
  const [selectedIncidentId, setSelectedIncidentId] = useState<string | null>(null);
  const [session, setSession] = useState<DemoSessionInfo | null>(() => getStoredSession());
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

  const refreshSession = useCallback(async () => {
    try {
      const next = await getDemoSession();
      setSession(next);
    } catch {
      // Non-blocking
    }
  }, []);

  useEffect(() => {
    refreshSystemStatus();
  }, [refreshSystemStatus]);

  // Non-blocking demo session bootstrap (visitor -> reviewer -> guest fallback)
  useEffect(() => {
    if (session) return;
    let cancelled = false;
    (async () => {
      try {
        const visitorSession = await createDemoSession({
          mode: 'visitor',
          reviewer_label: 'visitor',
        });
        if (!cancelled) setSession(visitorSession);
        return;
      } catch (err) {
        if (err instanceof CauseCallApiError && ![401, 403, 422].includes(err.status)) {
          if (!cancelled) {
            setSessionModalErr(err.message);
          }
          return;
        }
      }
      try {
        const revSession = await createDemoSession({
          mode: 'reviewer',
          reviewer_label: 'reviewer',
        });
        if (!cancelled) setSession(revSession);
      } catch (err) {
        if (err instanceof CauseCallApiError && (err.status === 401 || err.status === 403)) {
          try {
            const guestSession = await createDemoSession({
              mode: 'guest',
              reviewer_label: 'guest',
            });
            if (!cancelled) {
              setSession(guestSession);
              setSessionModalErr('Reviewer access code required for actions; running in Guest Read-Only mode.');
            }
          } catch {
            // Shell remains usable even if session endpoint is unavailable
          }
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [session]);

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

  const sessionPillText = useMemo(() => {
    if (!session) return 'Session';
    const roleLabel =
      session.role === 'reviewer' ? 'Reviewer' : session.role === 'visitor' ? 'Active' : 'Guest';
    const rem = formatRemainingMinutes(session.idle_expires_at || session.expires_at);
    const budget =
      typeof session.tool_calls_limit === 'number'
        ? `${session.tool_calls_used ?? 0}/${session.tool_calls_limit} tools`
        : `${session.quota_turns_remaining} turns`;
    return rem ? `${roleLabel} • ${rem} • ${budget}` : `${roleLabel} • ${budget}`;
  }, [session]);

  const openIncidentInWorkspace = (incidentId: string) => {
    setSelectedIncidentId(incidentId);
    setActiveView('workspace');
  };

  const openAudit = (incId?: string) => {
    setAuditIncidentId(incId || selectedIncidentId || undefined);
    setIsAuditOpen(true);
  };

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
    <div className="min-h-screen flex flex-col bg-[var(--cc-canvas)] text-[var(--cc-text)] overflow-x-clip">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:px-4 focus:py-2 focus:rounded-lg focus:bg-[var(--cc-accent)] focus:text-white focus:font-semibold"
      >
        Skip to main content
      </a>

      {/* Precision Navigation Header */}
      <header className="sticky top-0 z-40 border-b border-[var(--cc-border)] bg-[var(--cc-canvas)]/92 backdrop-blur-md">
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
                <span className="text-[11px] text-[var(--cc-text-muted)] truncate hidden xl:block mt-0.5">
                  Every incident has a cause. Just ask.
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

      {/* Main Three-View Body */}
      <main id="main-content" className="flex-1 flex flex-col min-h-0">
        {activeView === 'workspace' && (
          <WorkspaceScreen
            session={session}
            selectedIncidentId={selectedIncidentId}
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
        )}

        {activeView === 'incidents' && (
          <IncidentsScreen
            session={session}
            onOpenIncident={openIncidentInWorkspace}
            onNavigateSandbox={() => setActiveView('sandbox')}
          />
        )}

        {activeView === 'sandbox' && (
          <SandboxScreen
            session={session}
            onInvestigateIncident={openIncidentInWorkspace}
            onOpenSessionModal={() => setIsSessionModalOpen(true)}
          />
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
        onClose={() => setIsAuditOpen(false)}
        incidentId={auditIncidentId}
      />

      <ReviewerSessionModal
        isOpen={isSessionModalOpen}
        session={session}
        initialError={sessionModalErr}
        persistenceLabel={persistenceLabel}
        voiceModeLabel={voiceModeLabel}
        voiceModelLabel={voiceStatusInfo?.model}
        onOpenAudit={() => openAudit()}
        onClose={() => setIsSessionModalOpen(false)}
        onSessionUpdated={(next) => {
          setSession(next);
          setSessionModalErr(null);
        }}
      />
    </div>
  );
}
