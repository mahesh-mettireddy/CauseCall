import React, { useEffect, useRef, useState } from 'react';
import { DemoSessionInfo } from '../contracts';
import { createDemoSession, getEffectiveSessionExpiryMs, renewDemoSession, SessionLifecycleState } from '../api';
import { KeyRound, ShieldCheck, UserCheck, X } from 'lucide-react';

interface ReviewerSessionModalProps {
  isOpen: boolean;
  session: DemoSessionInfo | null;
  sessionState?: SessionLifecycleState;
  initialError?: string | null;
  persistenceLabel?: string;
  voiceModeLabel?: string;
  voiceModelLabel?: string;
  onOpenAudit?: () => void;
  onClose: () => void;
  onSessionUpdated: (session: DemoSessionInfo) => void;
}

export const ReviewerSessionModal: React.FC<ReviewerSessionModalProps> = ({
  isOpen,
  session,
  sessionState = 'active',
  initialError,
  persistenceLabel,
  voiceModeLabel,
  voiceModelLabel,
  onOpenAudit,
  onClose,
  onSessionUpdated,
}) => {
  const [accessCode, setAccessCode] = useState('');
  const [reviewerLabel, setReviewerLabel] = useState('reviewer');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(initialError || null);
  const inputRef = useRef<HTMLInputElement>(null);
  const prevFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    setError(initialError || null);
  }, [initialError]);

  useEffect(() => {
    if (!isOpen) return;
    prevFocusRef.current = document.activeElement as HTMLElement | null;
    inputRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose();
    };
    window.addEventListener('keydown', onKey);
    return () => {
      window.removeEventListener('keydown', onKey);
      prevFocusRef.current?.focus?.();
    };
  }, [isOpen, onClose]);

  if (!isOpen) return null;

  const handleSubmit = async (mode: 'visitor' | 'reviewer' | 'guest') => {
    setLoading(true);
    setError(null);
    try {
      const next = await createDemoSession({
        mode,
        access_code: mode === 'reviewer' ? accessCode.trim() || undefined : undefined,
        reviewer_label:
          reviewerLabel.trim() ||
          (mode === 'visitor' ? 'visitor' : mode === 'guest' ? 'guest' : 'reviewer'),
      });
      onSessionUpdated(next);
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to start session');
    } finally {
      setLoading(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-[var(--cc-backdrop)] backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="session-modal-title"
    >
      <div
        className="w-full max-w-md rounded-2xl bg-[var(--cc-surface)] border border-[var(--cc-border)] shadow-[var(--cc-shadow-lg)] overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-4 border-b border-[var(--cc-border)] bg-[var(--cc-surface-alt)] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <KeyRound className="w-5 h-5 text-[var(--cc-accent-fg)]" aria-hidden="true" />
            <h2 id="session-modal-title" className="text-base font-semibold text-[var(--cc-text)]">
              Session, Budgets &amp; Diagnostics
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close session dialog"
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-[var(--cc-text-muted)] hover:bg-[var(--cc-surface)] hover:text-[var(--cc-text)]"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        <div className="p-5 space-y-4 text-sm max-h-[82vh] overflow-y-auto">
          {session && (
            <div className="p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs space-y-1.5">
              <div className="flex items-center justify-between">
                <span className="text-[var(--cc-text-secondary)] font-medium">Current Role:</span>
                <span className="font-mono text-[var(--cc-accent-fg)] font-semibold">
                  {session.role === 'reviewer'
                    ? 'Active (Full Reviewer)'
                    : session.role === 'visitor'
                      ? 'Public Sandbox (Visitor)'
                      : 'Guest (Read-Only)'}
                </span>
              </div>
              <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                <span>Tenant Scope:</span>
                <span className="font-mono text-[var(--cc-text)]">{session.tenant_id}</span>
              </div>
              <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                <span>Turns &amp; Voice Budget:</span>
                <span className="font-mono text-[var(--cc-text)]">
                  {session.quota_turns_remaining} turns · {session.quota_voice_seconds_remaining}s voice
                </span>
              </div>
              {typeof session.tool_calls_limit === 'number' && (
                <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                  <span>Tool Calls:</span>
                  <span className="font-mono text-[var(--cc-text)]">
                    {session.tool_calls_used ?? 0} / {session.tool_calls_limit}
                  </span>
                </div>
              )}
              {typeof session.argon_calls_limit === 'number' && (
                <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                  <span>Independent Verification Calls:</span>
                  <span className="font-mono text-[var(--cc-text)]">
                    {session.argon_calls_used ?? 0} / {session.argon_calls_limit}
                  </span>
                </div>
              )}
              {typeof session.attachments_count === 'number' && (
                <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                  <span>Session Attachments:</span>
                  <span className="font-mono text-[var(--cc-text)]">{session.attachments_count} / 5</span>
                </div>
              )}
              <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                <span>Effective Expiry ({sessionState}):</span>
                <span className="font-mono text-[var(--cc-text)]">
                  {(() => {
                    const eff = getEffectiveSessionExpiryMs(session);
                    return eff ? new Date(eff).toLocaleTimeString() : '—';
                  })()}
                </span>
              </div>
              <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                <span>Absolute Lifetime:</span>
                <span className="font-mono text-[var(--cc-text-muted)]">
                  {new Date(session.expires_at).toLocaleTimeString()}
                </span>
              </div>
              {sessionState !== 'expired' && (
                <div className="pt-1">
                  <button
                    type="button"
                    disabled={loading}
                    onClick={async () => {
                      setLoading(true);
                      setError(null);
                      try {
                        const renewed = await renewDemoSession();
                        onSessionUpdated(renewed);
                      } catch (err) {
                        setError(err instanceof Error ? err.message : 'Unable to renew session');
                      } finally {
                        setLoading(false);
                      }
                    }}
                    className="w-full py-1.5 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-border)] text-xs font-medium text-[var(--cc-accent-fg)]"
                  >
                    Extend Idle Window (Keep Same Tenant)
                  </button>
                </div>
              )}
            </div>
          )}

          {(persistenceLabel || voiceModeLabel || voiceModelLabel || onOpenAudit) && (
            <div className="p-3.5 rounded-xl bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs space-y-1.5">
              <div className="font-semibold text-[var(--cc-text)] mb-1">System Diagnostics</div>
              {persistenceLabel && (
                <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                  <span>State Store:</span>
                  <span className="font-mono text-[var(--cc-text)]">{persistenceLabel}</span>
                </div>
              )}
              {voiceModeLabel && (
                <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                  <span>Voice Transport:</span>
                  <span className="font-mono text-[var(--cc-text)]">{voiceModeLabel}</span>
                </div>
              )}
              {voiceModelLabel && (
                <div className="flex items-center justify-between text-[var(--cc-text-secondary)]">
                  <span>Live Model:</span>
                  <span className="font-mono text-[var(--cc-text)]">{voiceModelLabel}</span>
                </div>
              )}
              {onOpenAudit && (
                <div className="pt-1.5">
                  <button
                    type="button"
                    onClick={() => {
                      onClose();
                      onOpenAudit();
                    }}
                    className="w-full min-h-[38px] inline-flex items-center justify-center gap-2 px-3 py-1.5 rounded-lg bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-elevated)] border border-[var(--cc-accent-border)] text-xs font-semibold text-[var(--cc-accent-fg)]"
                  >
                    <ShieldCheck className="w-4 h-4" aria-hidden="true" />
                    <span>Open Cryptographic Audit Ledger</span>
                  </button>
                </div>
              )}
            </div>
          )}

          <p className="text-xs text-[var(--cc-text-muted)] leading-relaxed">
            Visitor &amp; Reviewer modes unlock scoped investigation, live voice, attachments, and explicit on-screen action approvals.
          </p>

          <div className="space-y-3">
            <div>
              <label htmlFor="reviewer-label-input" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
                Operator Label
              </label>
              <input
                id="reviewer-label-input"
                type="text"
                value={reviewerLabel}
                onChange={(e) => setReviewerLabel(e.target.value)}
                maxLength={64}
                className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)] text-sm"
                placeholder="visitor"
              />
            </div>

            <div>
              <label htmlFor="access-code-input" className="block text-xs font-medium text-[var(--cc-text-secondary)] mb-1">
                Reviewer Access Code (optional for Visitor)
              </label>
              <input
                ref={inputRef}
                id="access-code-input"
                type="password"
                value={accessCode}
                onChange={(e) => setAccessCode(e.target.value)}
                autoComplete="off"
                maxLength={128}
                className="w-full min-h-[42px] px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)] text-sm"
                placeholder="Enter access code if required"
              />
            </div>
          </div>

          {error && (
            <div className="p-3 rounded-lg bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-xs text-[var(--cc-danger-fg)]" role="alert">
              {error}
            </div>
          )}

          <div className="flex flex-col sm:flex-row gap-2 pt-1">
            <button
              type="button"
              disabled={loading}
              onClick={() => handleSubmit('visitor')}
              className="flex-1 min-h-[44px] inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white font-semibold text-xs transition-colors disabled:opacity-50"
            >
              <ShieldCheck className="w-4 h-4" aria-hidden="true" />
              {loading ? 'Starting…' : 'Visitor Session'}
            </button>
            <button
              type="button"
              disabled={loading}
              onClick={() => handleSubmit('reviewer')}
              className="flex-1 min-h-[44px] inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-accent-border)] font-semibold text-xs transition-colors disabled:opacity-50"
            >
              <KeyRound className="w-4 h-4 text-[var(--cc-accent-fg)]" aria-hidden="true" />
              Reviewer
            </button>
            <button
              type="button"
              disabled={loading}
              onClick={() => handleSubmit('guest')}
              className="min-h-[44px] inline-flex items-center justify-center gap-1.5 px-3 py-2 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text-secondary)] border border-[var(--cc-border)] font-medium text-xs transition-colors disabled:opacity-50"
            >
              <UserCheck className="w-4 h-4" aria-hidden="true" />
              Guest
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
