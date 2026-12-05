import React, { useEffect, useRef, useState } from 'react';
import { DemoSessionInfo } from '../contracts';
import { createDemoSession } from '../api';
import { KeyRound, ShieldCheck, UserCheck, X } from 'lucide-react';

interface ReviewerSessionModalProps {
  isOpen: boolean;
  session: DemoSessionInfo | null;
  initialError?: string | null;
  onClose: () => void;
  onSessionUpdated: (session: DemoSessionInfo) => void;
}

export const ReviewerSessionModal: React.FC<ReviewerSessionModalProps> = ({
  isOpen,
  session,
  initialError,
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

  const handleSubmit = async (mode: 'reviewer' | 'guest') => {
    setLoading(true);
    setError(null);
    try {
      const next = await createDemoSession({
        mode,
        access_code: mode === 'reviewer' ? accessCode.trim() || undefined : undefined,
        reviewer_label: reviewerLabel.trim() || 'reviewer',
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
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/75 backdrop-blur-sm p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-labelledby="session-modal-title"
    >
      <div
        className="w-full max-w-md rounded-xl bg-[#18212E] border border-[#2A3649] shadow-2xl overflow-hidden"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="px-5 py-4 border-b border-[#2A3649] bg-[#10151E] flex items-center justify-between">
          <div className="flex items-center gap-2.5">
            <KeyRound className="w-5 h-5 text-[#818CF8]" aria-hidden="true" />
            <h2 id="session-modal-title" className="text-base font-semibold text-slate-100">
              Demo Session &amp; Reviewer Access
            </h2>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close session dialog"
            className="min-w-[44px] min-h-[44px] flex items-center justify-center rounded-lg text-slate-300 hover:bg-slate-800 hover:text-white"
          >
            <X className="w-5 h-5" aria-hidden="true" />
          </button>
        </div>

        <div className="p-5 space-y-4 text-sm">
          {session && (
            <div className="p-3 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs space-y-1">
              <div className="flex items-center justify-between">
                <span className="text-slate-300 font-medium">Current Role:</span>
                <span className="font-mono text-[#818CF8] font-semibold">
                  {session.role === 'reviewer' ? 'Reviewer (Full Scoped)' : 'Guest (Read-Only)'}
                </span>
              </div>
              <div className="flex items-center justify-between text-slate-300">
                <span>Tenant Scope:</span>
                <span className="font-mono">{session.tenant_id}</span>
              </div>
              <div className="flex items-center justify-between text-slate-300">
                <span>Remaining Quotas:</span>
                <span className="font-mono">
                  {session.quota_turns_remaining} turns • {session.quota_voice_seconds_remaining}s voice
                </span>
              </div>
            </div>
          )}

          <p className="text-xs text-slate-300 leading-relaxed">
            Reviewer mode unlocks scoped sandbox runs, live voice, and canonical proposal approvals.
            Guest mode allows read-only inspection of evidence and audit records without mutations.
          </p>

          <div className="space-y-3">
            <div>
              <label htmlFor="reviewer-label-input" className="block text-xs font-medium text-slate-200 mb-1">
                Reviewer Label
              </label>
              <input
                id="reviewer-label-input"
                type="text"
                value={reviewerLabel}
                onChange={(e) => setReviewerLabel(e.target.value)}
                maxLength={64}
                className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-slate-100 text-sm"
                placeholder="reviewer"
              />
            </div>

            <div>
              <label htmlFor="access-code-input" className="block text-xs font-medium text-slate-200 mb-1">
                Reviewer Access Code (optional if not configured on server)
              </label>
              <input
                ref={inputRef}
                id="access-code-input"
                type="password"
                value={accessCode}
                onChange={(e) => setAccessCode(e.target.value)}
                autoComplete="off"
                maxLength={128}
                className="w-full min-h-[44px] px-3 py-2 rounded-lg bg-[#10151E] border border-[#2A3649] text-slate-100 text-sm"
                placeholder="Enter access code if required"
              />
            </div>
          </div>

          {error && (
            <div className="p-3 rounded-lg bg-rose-950/70 border border-[#EF4444]/60 text-xs text-rose-200" role="alert">
              {error}
            </div>
          )}

          <div className="flex flex-col sm:flex-row gap-2.5 pt-1">
            <button
              type="button"
              disabled={loading}
              onClick={() => handleSubmit('reviewer')}
              className="flex-1 min-h-[44px] inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white font-semibold text-xs transition-colors disabled:opacity-50"
            >
              <ShieldCheck className="w-4 h-4" aria-hidden="true" />
              {loading ? 'Starting…' : 'Start Reviewer Session'}
            </button>
            <button
              type="button"
              disabled={loading}
              onClick={() => handleSubmit('guest')}
              className="min-h-[44px] inline-flex items-center justify-center gap-2 px-4 py-2 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] font-medium text-xs transition-colors disabled:opacity-50"
            >
              <UserCheck className="w-4 h-4" aria-hidden="true" />
              Guest Read-Only
            </button>
          </div>
        </div>
      </div>
    </div>
  );
};
