import React from 'react';
import { VoiceState } from '../contracts';

export type VoiceDisplayStatus =
  | 'Ready'
  | 'Requesting Mic'
  | 'Connecting'
  | 'Listening'
  | 'Muted'
  | 'Investigating'
  | 'Speaking'
  | 'Interrupted'
  | 'Error'
  | 'Quota Exhausted'
  | 'Disconnected';

export function resolveVoiceDisplayStatus(
  voiceState: VoiceState,
  opts?: { interrupted?: boolean; nativeLive?: boolean; muted?: boolean }
): VoiceDisplayStatus {
  if (opts?.interrupted) return 'Interrupted';
  switch (voiceState) {
    case 'requesting_mic':
      return 'Requesting Mic';
    case 'connecting':
    case 'reconnecting':
      return 'Connecting';
    case 'listening':
    case 'awaiting_approval':
      return opts?.muted ? 'Muted' : 'Listening';
    case 'investigating':
      return 'Investigating';
    case 'speaking':
      return 'Speaking';
    case 'quota_exhausted':
      return 'Quota Exhausted';
    case 'error':
      return 'Error';
    case 'stopped':
    case 'unavailable':
      return 'Disconnected';
    case 'ready':
    default:
      return 'Ready';
  }
}

interface VoiceOrbProps {
  status: VoiceDisplayStatus;
  rmsLevel: number;
  muted?: boolean;
  size?: 'lg' | 'sm';
  onClick?: () => void;
  disabled?: boolean;
  ariaLabel?: string;
}

const BAR_WEIGHTS = [0.42, 0.72, 1.0, 0.85, 0.94, 0.68, 0.45];

export const VoiceOrb: React.FC<VoiceOrbProps> = ({
  status,
  rmsLevel,
  muted = false,
  size = 'lg',
  onClick,
  disabled = false,
  ariaLabel,
}) => {
  const isLg = size === 'lg';
  const clampedRms = Math.max(0, Math.min(100, rmsLevel));

  const ringColor =
    status === 'Listening'
      ? 'border-[var(--cc-success)] bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] shadow-[0_0_0_1px_var(--cc-success-border)]'
      : status === 'Speaking'
        ? 'border-[var(--cc-accent)] bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] shadow-[0_0_0_1px_var(--cc-accent-border)]'
        : status === 'Investigating' || status === 'Connecting' || status === 'Requesting Mic'
          ? 'border-[var(--cc-accent-border)] bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)]'
          : status === 'Interrupted'
            ? 'border-[var(--cc-warning-border)] bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)]'
            : status === 'Error' || status === 'Quota Exhausted'
              ? 'border-[var(--cc-danger-border)] bg-[var(--cc-danger-soft)] text-[var(--cc-danger-fg)]'
              : status === 'Disconnected'
                ? 'border-[var(--cc-border-strong)] bg-[var(--cc-surface-alt)] text-[var(--cc-text-muted)]'
                : 'border-[var(--cc-accent-border)] bg-[var(--cc-surface-elevated)] text-[var(--cc-accent-fg)] shadow-[var(--cc-shadow-sm)]';

  const barColor =
    status === 'Listening'
      ? 'bg-[var(--cc-success)]'
      : status === 'Interrupted'
        ? 'bg-[var(--cc-warning)]'
        : status === 'Error' || status === 'Quota Exhausted'
          ? 'bg-[var(--cc-danger)]'
          : status === 'Disconnected' || status === 'Muted'
            ? 'bg-[var(--cc-text-muted)]'
            : 'bg-[var(--cc-accent)]';

  const scaleFactor =
    status === 'Listening' && !muted
      ? 1 + Math.min(0.1, clampedRms / 1000)
      : 1;

  const orbCore = (
    <div
      className={`relative inline-flex items-center justify-center rounded-full border transition-all duration-200 select-none ${ringColor} ${
        isLg ? 'w-20 h-20 sm:w-24 sm:h-24' : 'w-10 h-10 shrink-0'
      }`}
      style={{ transform: `scale(${scaleFactor})` }}
    >
      {/* Subtle state pulse ring only during active genuine states */}
      {(status === 'Connecting' || status === 'Listening' || status === 'Speaking') && !muted && (
        <span
          aria-hidden="true"
          className={`cc-orb-ring pointer-events-none absolute inset-0 rounded-full border ${
            status === 'Listening'
              ? 'border-[var(--cc-success-border)]'
              : 'border-[var(--cc-accent-border)]'
          }`}
        />
      )}

      {/* Calm subtle breath when Ready */}
      {status === 'Ready' && isLg && (
        <span
          aria-hidden="true"
          className="cc-orb-breathe pointer-events-none absolute inset-1.5 rounded-full border border-[var(--cc-border)]"
        />
      )}

      {/* Reactive 7-bar (lg) or 5-bar (sm) genuine level indicator */}
      <div
        aria-hidden="true"
        className={`flex items-center justify-center ${isLg ? 'gap-1.5 h-8' : 'gap-[3px] h-4'}`}
      >
        {(isLg ? BAR_WEIGHTS : BAR_WEIGHTS.slice(1, 6)).map((weight, idx) => {
          let pct = 22;
          if (status === 'Disconnected') {
            pct = 18;
          } else if (status === 'Interrupted') {
            pct = idx % 2 === 0 ? 34 : 18;
          } else if (status === 'Listening' && !muted) {
            pct = Math.max(20, Math.min(100, Math.round(18 + clampedRms * weight * 0.85)));
          } else if (status === 'Speaking') {
            pct = Math.round(36 + weight * 48);
          } else if (status === 'Investigating' || status === 'Connecting') {
            pct = Math.round(28 + weight * 32);
          } else {
            // Ready
            pct = Math.round(22 + weight * 26);
          }

          return (
            <span
              key={idx}
              className={`rounded-full transition-all duration-100 ${barColor} ${
                isLg ? 'w-[3px]' : 'w-[2px]'
              }`}
              style={{ height: `${pct}%` }}
            />
          );
        })}
      </div>
    </div>
  );

  if (onClick) {
    return (
      <button
        type="button"
        onClick={onClick}
        disabled={disabled}
        aria-label={ariaLabel || `Voice assistant status: ${status}`}
        className="group rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--cc-accent-fg)] focus-visible:ring-offset-2 disabled:opacity-50"
      >
        {orbCore}
      </button>
    );
  }

  return (
    <div role="img" aria-label={ariaLabel || `Voice assistant status: ${status}`}>
      {orbCore}
    </div>
  );
};
