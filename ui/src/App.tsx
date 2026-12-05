import React, { useCallback, useEffect, useState } from 'react';
import { DemoSessionInfo, VoiceState } from './contracts';
import {
  CauseCallApiError,
  CauseCallReadiness,
  createDemoSession,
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
  AlertTriangle,
  Database,
  FlaskConical,
  KeyRound,
  Layers,
  ListChecks,
  Menu,
  MessageSquare,
  Moon,
  Radio,
  RefreshCw,
  ShieldCheck,
  Sun,
  WifiOff,
  X,
} from 'lucide-react';

type AppView = 'workspace' | 'incidents' | 'sandbox';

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

  useEffect(() => {
    refreshSystemStatus();
  }, [refreshSystemStatus]);

  // Non-blocking demo session bootstrap
  useEffect(() => {
    if (session) return;
    let cancelled = false;
    (async () => {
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
        ? 'Degraded / Unavailable'
        : isNativeLiveAvailable
          ? 'Native Live Ready'
          : 'Degraded / Unavailable';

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
    <div className="min-h-screen flex flex-col bg-[#10151E] text-slate-100 overflow-x-clip">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:px-4 focus:py-2 focus:rounded-lg focus:bg-[#4F46E5] focus:text-white focus:font-semibold"
      >
        Skip to main content
      </a>

      {/* Top Navigation & Telemetry Header (immediate render, zero blocking spinner) */}
      <header className="sticky top-0 z-40 border-b border-[#2A3649] bg-[#10151E]/95 backdrop-blur">
        <div className="max-w-[1600px] mx-auto px-3 sm:px-4 lg:px-6 h-16 flex items-center justify-between gap-2 lg:gap-3">
          {/* Brand + Mobile Menu Button */}
          <div className="flex items-center gap-2 lg:gap-2.5 shrink-0">
            <button
              type="button"
              onClick={() => setMobileNavOpen(true)}
              aria-label="Open navigation menu"
              className="md:hidden min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg bg-[#18212E] border border-[#2A3649] text-slate-200"
            >
              <Menu className="w-5 h-5" aria-hidden="true" />
            </button>

            <div className="w-9 h-9 rounded-xl bg-[#4F46E5] flex items-center justify-center text-white shrink-0 border border-[#818CF8]/40">
              <Layers className="w-5 h-5" aria-hidden="true" />
            </div>

            <div className="min-w-0">
              <div className="flex items-center gap-2">
                <span className="font-bold text-base sm:text-lg tracking-tight text-white">
                  CauseCall
                </span>
                <span className="hidden lg:inline-flex items-center gap-1 text-[11px] font-mono font-semibold px-2 py-0.5 rounded bg-amber-950/90 text-amber-200 border border-[#F59E0B]/50">
                  <AlertTriangle className="w-3 h-3 text-[#F59E0B]" aria-hidden="true" />
                  Synthetic Demo Only
                </span>
              </div>
              <p className="text-xs text-slate-300 truncate hidden lg:block">
                Every incident has a cause. Just ask.
              </p>
            </div>
          </div>

          {/* Primary Three-View Navigation Tabs */}
          <nav
            role="tablist"
            aria-label="Primary sections"
            className="hidden md:flex shrink-0 items-center gap-1 p-1 rounded-xl bg-[#18212E] border border-[#2A3649]"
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
                  className={`min-h-[40px] inline-flex items-center gap-1.5 lg:gap-2 px-2.5 lg:px-4 py-1.5 rounded-lg text-xs font-semibold transition-colors whitespace-nowrap ${
                    active
                      ? 'bg-[#4F46E5] text-white'
                      : 'text-slate-300 hover:text-white hover:bg-[#10151E]'
                  }`}
                >
                  <Icon className="w-4 h-4" aria-hidden="true" />
                  <span>{label}</span>
                </button>
              );
            })}
          </nav>

          {/* Right Status Pills + Session & Audit Controls */}
          <div className="flex items-center gap-2 shrink-0">
            {/* Voice Provider Mode Pill */}
            <div
              title={voiceStatusInfo?.reason || 'Voice provider status'}
              className={`hidden xl:inline-flex items-center gap-1.5 text-xs font-mono px-2.5 py-1.5 rounded-lg border ${
                isNativeLiveAvailable
                  ? 'bg-emerald-950/80 text-emerald-200 border-[#22C55E]/50'
                  : 'bg-amber-950/80 text-amber-200 border-[#F59E0B]/50'
              }`}
            >
              {isNativeLiveAvailable ? (
                <Radio className="w-3.5 h-3.5 text-[#22C55E]" aria-hidden="true" />
              ) : (
                <WifiOff className="w-3.5 h-3.5 text-[#F59E0B]" aria-hidden="true" />
              )}
              <span>{voiceModeLabel}</span>
            </div>

            {/* Persistence Store Pill */}
            <div className="hidden lg:inline-flex items-center gap-1.5 text-xs font-mono px-2.5 py-1.5 rounded-lg bg-[#18212E] border border-[#2A3649] text-slate-200">
              <Database className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
              <span>{persistenceLabel}</span>
              {readinessError && (
                <button
                  type="button"
                  onClick={refreshSystemStatus}
                  aria-label="Retry readiness check"
                  className="ml-1 text-[#818CF8] hover:text-white"
                >
                  <RefreshCw className="w-3 h-3" aria-hidden="true" />
                </button>
              )}
            </div>

            {/* Session Role Button */}
            <button
              type="button"
              onClick={() => setIsSessionModalOpen(true)}
              className="min-h-[44px] inline-flex items-center gap-1.5 px-2.5 lg:px-3 py-1.5 rounded-lg bg-[#18212E] hover:bg-slate-800 border border-[#2A3649] text-xs font-medium text-slate-100 whitespace-nowrap"
            >
              <KeyRound className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              <span className="hidden sm:inline">
                {session ? (session.role === 'reviewer' ? 'Reviewer' : 'Guest Read-Only') : 'Session'}
              </span>
            </button>

            {/* Audit Ledger Button */}
            <button
              type="button"
              onClick={() => openAudit()}
              aria-label="Audit Ledger"
              className="min-h-[44px] inline-flex items-center gap-1.5 px-2.5 lg:px-3 py-1.5 rounded-lg bg-[#18212E] hover:bg-slate-800 border border-[#6366F1]/50 text-xs font-semibold text-slate-100 whitespace-nowrap"
            >
              <ShieldCheck className="w-4 h-4 text-[#818CF8]" aria-hidden="true" />
              <span className="hidden lg:inline">Audit Ledger</span>
              <span className="hidden sm:inline lg:hidden">Audit</span>
            </button>

            {/* Theme Toggle */}
            <button
              type="button"
              onClick={() => setLightTheme((v) => !v)}
              aria-label={lightTheme ? 'Switch to dark theme' : 'Switch to light theme'}
              className="min-w-[44px] min-h-[44px] hidden sm:inline-flex items-center justify-center rounded-lg bg-[#18212E] hover:bg-slate-800 border border-[#2A3649] text-slate-200"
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
          className="fixed inset-0 z-50 md:hidden flex bg-black/75"
          onClick={() => setMobileNavOpen(false)}
          role="dialog"
          aria-modal="true"
          aria-label="Mobile navigation"
        >
          <div
            className="w-72 max-w-[85vw] h-full bg-[#18212E] border-r border-[#2A3649] p-4 flex flex-col gap-3"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between border-b border-[#2A3649] pb-3">
              <span className="font-bold text-base text-white">CauseCall</span>
              <button
                type="button"
                onClick={() => setMobileNavOpen(false)}
                aria-label="Close navigation menu"
                className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-200 hover:bg-slate-800"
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
                    className={`min-h-[44px] flex items-center gap-2.5 px-3 py-2 rounded-lg text-sm font-semibold ${
                      active
                        ? 'bg-[#4F46E5] text-white'
                        : 'text-slate-200 hover:bg-[#10151E]'
                    }`}
                  >
                    <Icon className="w-4 h-4" aria-hidden="true" />
                    <span>{label}</span>
                  </button>
                );
              })}
            </div>
            <div className="mt-auto pt-3 border-t border-[#2A3649] text-xs font-mono text-slate-300 space-y-1">
              <div>Voice: {voiceModeLabel}</div>
              <div>Store: {persistenceLabel}</div>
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
        onClose={() => setIsSessionModalOpen(false)}
        onSessionUpdated={(next) => {
          setSession(next);
          setSessionModalErr(null);
        }}
      />
    </div>
  );
}
