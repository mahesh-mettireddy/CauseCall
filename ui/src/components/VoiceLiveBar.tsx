import React, { useCallback, useEffect, useRef, useState } from 'react';
import { DemoSessionInfo, ProposalRecord, VoiceState } from '../contracts';
import { VoiceLiveStatusInfo } from '../api';
import { resolveVoiceDisplayStatus, VoiceOrb } from './VoiceOrb';
import {
  AlertTriangle,
  Check,
  Mic,
  MicOff,
  Square,
  VolumeX,
} from 'lucide-react';

export interface VoiceLiveBarProps {
  session: DemoSessionInfo | null;
  incidentId?: string | null;
  pendingProposal?: ProposalRecord | null;
  voiceStatusInfo: VoiceLiveStatusInfo | null;
  languageHint?: string;
  variant?: 'hero' | 'dock';
  investigatingExternal?: boolean;
  onLanguageHintChange?: (lang: string) => void;
  onUserTranscriptFinal?: (text: string) => void;
  onAssistantTranscriptFinal?: (text: string) => void;
  onProposalReadback?: (payload: Record<string, any>) => void;
  onConfirmationFeedback?: (fb: {
    accepted: boolean;
    intent: string;
    reason: string;
    transcript: string;
    requiresOnScreenApproval?: boolean;
  }) => void;
  onVoiceStateChange?: (state: VoiceState, nativeLive: boolean) => void;
  onToolEvent?: (evt: Record<string, any>) => void;
  onFallbackToText?: (correctedText: string) => void;
  onMicDenied?: () => void;
}

const LANGUAGE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '', label: 'Auto (EN/HI/TE)' },
  { value: 'en', label: 'English' },
  { value: 'hi', label: 'Hindi (हिन्दी)' },
  { value: 'te', label: 'Telugu (తెలుగు)' },
  { value: 'hinglish', label: 'Hinglish' },
  { value: 'tenglish', label: 'Tenglish' },
];

const MAX_RECONNECT_ATTEMPTS = 2;

export const VoiceLiveBar: React.FC<VoiceLiveBarProps> = ({
  session,
  incidentId,
  pendingProposal,
  voiceStatusInfo,
  languageHint: controlledLang,
  variant = 'dock',
  investigatingExternal = false,
  onLanguageHintChange,
  onUserTranscriptFinal,
  onAssistantTranscriptFinal,
  onProposalReadback,
  onConfirmationFeedback,
  onVoiceStateChange,
  onToolEvent,
  onFallbackToText,
  onMicDenied,
}) => {
  const [voiceState, setVoiceState] = useState<VoiceState>(
    voiceStatusInfo && !voiceStatusInfo.native_live_configured ? 'unavailable' : 'ready'
  );
  const [nativeLive, setNativeLive] = useState<boolean>(false);
  const [muted, setMuted] = useState(false);
  const [interrupted, setInterrupted] = useState(false);
  const [rmsLevel, setRmsLevel] = useState(0);
  const [localLang, setLocalLang] = useState(controlledLang || '');
  const [userCaption, setUserCaption] = useState('');
  const [assistantCaption, setAssistantCaption] = useState('');
  const [editableCaption, setEditableCaption] = useState('');
  const [statusReason, setStatusReason] = useState<string | null>(
    voiceStatusInfo?.reason || null
  );
  const [micPermissionDenied, setMicPermissionDenied] = useState(false);
  const [measuredAckMs, setMeasuredAckMs] = useState<number | null>(null);
  const [liveStatusAnnouncement, setLiveStatusAnnouncement] = useState('');

  const effectiveLang = controlledLang !== undefined ? controlledLang : localLang;
  const setEffectiveLang = (next: string) => {
    setLocalLang(next);
    onLanguageHintChange?.(next);
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(
        JSON.stringify({
          type: 'session_init',
          incident_id: incidentId || undefined,
          language_hint: next || undefined,
        })
      );
    }
  };

  const wsRef = useRef<WebSocket | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const captureCtxRef = useRef<AudioContext | null>(null);
  const workletNodeRef = useRef<AudioWorkletNode | null>(null);
  const scriptNodeRef = useRef<ScriptProcessorNode | null>(null);
  const playCtxRef = useRef<AudioContext | null>(null);
  const activeSourcesRef = useRef<Set<AudioBufferSourceNode>>(new Set());
  const nextPlayTimeRef = useRef<number>(0);
  const mutedRef = useRef(false);
  const voiceStateRef = useRef<VoiceState>(voiceState);
  const reconnectCountRef = useRef(0);
  const manualStopRef = useRef(false);
  const interruptTimerRef = useRef<number | null>(null);

  const markInterrupted = useCallback(() => {
    setInterrupted(true);
    if (interruptTimerRef.current !== null) {
      window.clearTimeout(interruptTimerRef.current);
    }
    interruptTimerRef.current = window.setTimeout(() => {
      setInterrupted(false);
      interruptTimerRef.current = null;
    }, 1800);
  }, []);

  useEffect(() => {
    mutedRef.current = muted;
  }, [muted]);

  const effectiveState: VoiceState =
    investigatingExternal && (voiceState === 'ready' || voiceState === 'listening')
      ? 'investigating'
      : voiceState;

  const displayStatus = resolveVoiceDisplayStatus(effectiveState, {
    interrupted,
    nativeLive,
    muted,
  });

  useEffect(() => {
    voiceStateRef.current = voiceState;
    onVoiceStateChange?.(voiceState, nativeLive);
    setLiveStatusAnnouncement(`Voice status: ${displayStatus}`);
  }, [voiceState, nativeLive, displayStatus, onVoiceStateChange]);

  useEffect(() => {
    if (voiceStatusInfo && !voiceStatusInfo.native_live_configured && voiceState === 'ready') {
      setVoiceState('unavailable');
      setNativeLive(false);
      setStatusReason(
        voiceStatusInfo.reason ||
          'Live Gemini voice is currently paused; continue using text below.'
      );
    }
  }, [voiceStatusInfo, voiceState]);

  const stopPlaybackImmediately = useCallback(() => {
    activeSourcesRef.current.forEach((src) => {
      try {
        src.stop();
        src.disconnect();
      } catch {
        // node already stopped
      }
    });
    activeSourcesRef.current.clear();
    if (playCtxRef.current) {
      nextPlayTimeRef.current = playCtxRef.current.currentTime;
    } else {
      nextPlayTimeRef.current = 0;
    }
  }, []);

  const playPcm24kChunk = useCallback((rawBuffer: ArrayBuffer) => {
    if (rawBuffer.byteLength < 2) return;
    const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
    if (!AudioCtx) return;

    if (!playCtxRef.current || playCtxRef.current.state === 'closed') {
      playCtxRef.current = new AudioCtx({ sampleRate: 24000 });
      nextPlayTimeRef.current = playCtxRef.current.currentTime;
    }
    const ctx = playCtxRef.current;
    if (ctx.state === 'suspended') {
      ctx.resume().catch(() => {});
    }

    const int16 = new Int16Array(rawBuffer);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 32768;
    }
    const audioBuf = ctx.createBuffer(1, float32.length, 24000);
    audioBuf.copyToChannel(float32, 0);

    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(ctx.destination);

    const startAt = Math.max(ctx.currentTime + 0.01, nextPlayTimeRef.current);
    nextPlayTimeRef.current = startAt + audioBuf.duration;
    activeSourcesRef.current.add(src);
    src.onended = () => {
      activeSourcesRef.current.delete(src);
    };
    src.start(startAt);
  }, []);

  const stopAudioCapture = useCallback(() => {
    if (workletNodeRef.current) {
      workletNodeRef.current.disconnect();
      workletNodeRef.current = null;
    }
    if (scriptNodeRef.current) {
      scriptNodeRef.current.disconnect();
      scriptNodeRef.current = null;
    }
    if (captureCtxRef.current) {
      captureCtxRef.current.close().catch(() => {});
      captureCtxRef.current = null;
    }
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((t) => t.stop());
      streamRef.current = null;
    }
    setRmsLevel(0);
  }, []);

  const stopSession = useCallback(
    (finalState: VoiceState = 'stopped') => {
      manualStopRef.current = true;
      setInterrupted(false);
      stopAudioCapture();
      stopPlaybackImmediately();
      if (wsRef.current) {
        try {
          if (wsRef.current.readyState === WebSocket.OPEN) {
            wsRef.current.send(JSON.stringify({ type: 'audio_end', speech_end_ms: Date.now() }));
          }
          wsRef.current.close();
        } catch {
          // ignore
        }
        wsRef.current = null;
      }
      setNativeLive(false);
      setVoiceState(finalState);
    },
    [stopAudioCapture, stopPlaybackImmediately]
  );

  useEffect(() => {
    return () => {
      if (interruptTimerRef.current !== null) {
        window.clearTimeout(interruptTimerRef.current);
      }
      stopSession('stopped');
      if (playCtxRef.current) {
        playCtxRef.current.close().catch(() => {});
        playCtxRef.current = null;
      }
    };
  }, [stopSession]);

  const sendBargeIn = useCallback(() => {
    stopPlaybackImmediately();
    markInterrupted();
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'barge_in', speech_end_ms: Date.now() }));
    }
    if (nativeLive) {
      setVoiceState('listening');
    }
  }, [markInterrupted, nativeLive, stopPlaybackImmediately]);

  const startAudioCapture = useCallback(
    async (ws: WebSocket) => {
      if (!navigator.mediaDevices?.getUserMedia) {
        setMicPermissionDenied(true);
        setStatusReason('Microphone capture unavailable in this browser; continuing in text mode below.');
        onMicDenied?.();
        return;
      }
      let stream: MediaStream;
      try {
        stream = await navigator.mediaDevices.getUserMedia({
          audio: {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
            channelCount: 1,
          },
        });
      } catch {
        setMicPermissionDenied(true);
        setStatusReason(
          'Microphone permission denied. Switched to immediate text mode — type below or enable mic access and retry.'
        );
        onMicDenied?.();
        return;
      }

      setMicPermissionDenied(false);
      streamRef.current = stream;

      const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
      const ctx = new AudioCtx();
      captureCtxRef.current = ctx;
      const source = ctx.createMediaStreamSource(stream);

      let lastBargeInAt = 0;
      const forwardPcm = (buffer: ArrayBuffer, rms: number) => {
        const pct = Math.min(100, Math.round(rms * 320));
        setRmsLevel(mutedRef.current ? 0 : pct);
        if (mutedRef.current || ws.readyState !== WebSocket.OPEN) return;
        const nowMs = Date.now();
        if (voiceStateRef.current === 'speaking' && rms > 0.08 && nowMs - lastBargeInAt >= 400) {
          lastBargeInAt = nowMs;
          stopPlaybackImmediately();
          markInterrupted();
          ws.send(JSON.stringify({ type: 'barge_in', speech_end_ms: nowMs }));
        }
        if (buffer.byteLength <= 65536) {
          ws.send(buffer);
        }
      };

      if (ctx.audioWorklet) {
        try {
          await ctx.audioWorklet.addModule('/pcm-worklet.js');
          const worklet = new AudioWorkletNode(ctx, 'causecall-pcm-processor');
          worklet.port.onmessage = (evt) => {
            if (evt.data?.type === 'pcm' && evt.data.buffer) {
              forwardPcm(evt.data.buffer as ArrayBuffer, Number(evt.data.rms || 0));
            }
          };
          source.connect(worklet);
          workletNodeRef.current = worklet;
          return;
        } catch {
          // Fall back to ScriptProcessorNode below
        }
      }

      const proc = ctx.createScriptProcessor(2048, 1, 1);
      proc.onaudioprocess = (e) => {
        const input = e.inputBuffer.getChannelData(0);
        const ratio = ctx.sampleRate / 16000;
        const outLen = Math.max(1, Math.floor(input.length / ratio));
        const pcm = new Int16Array(outLen);
        let sumSq = 0;
        for (let i = 0; i < outLen; i++) {
          const s = Math.max(-1, Math.min(1, input[Math.min(input.length - 1, Math.floor(i * ratio))] || 0));
          sumSq += s * s;
          pcm[i] = s < 0 ? Math.round(s * 32768) : Math.round(s * 32767);
        }
        forwardPcm(pcm.buffer, Math.sqrt(sumSq / outLen));
      };
      source.connect(proc);
      proc.connect(ctx.destination);
      scriptNodeRef.current = proc;
    },
    [markInterrupted, onMicDenied, stopPlaybackImmediately]
  );

  const canUseVoice = Boolean(
    session &&
      (session.role === 'reviewer' ||
        session.scopes?.some((s) => ['*', 'voice', 'voice:live'].includes(s.toLowerCase())))
  );

  const connectVoice = useCallback(async () => {
    if (!session) {
      setStatusReason('Session initializing — retry in a moment or type below.');
      setVoiceState('error');
      return;
    }
    if (!canUseVoice) {
      setStatusReason('Guest read-only sessions cannot open Live voice. Switch to an Active session.');
      setVoiceState('unavailable');
      return;
    }

    manualStopRef.current = false;
    setInterrupted(false);
    setStatusReason(null);
    setMeasuredAckMs(null);
    setVoiceState('connecting');

    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const qs = new URLSearchParams({ session_id: session.session_id });
    if (incidentId) qs.set('incident_id', incidentId);
    if (effectiveLang) qs.set('language_hint', effectiveLang);
    const ws = new WebSocket(`${proto}//${window.location.host}/api/voice/live?${qs.toString()}`);
    ws.binaryType = 'arraybuffer';
    wsRef.current = ws;

    ws.onopen = async () => {
      reconnectCountRef.current = 0;
      await startAudioCapture(ws);
    };

    ws.onmessage = (evt) => {
      if (evt.data instanceof ArrayBuffer) {
        playPcm24kChunk(evt.data);
        return;
      }
      if (typeof evt.data !== 'string') return;
      try {
        const msg = JSON.parse(evt.data) as Record<string, any>;
        const t = String(msg.type || '');
        if (t === 'session_ready') {
          setInterrupted(false);
          setNativeLive(Boolean(msg.native_live));
          setVoiceState((msg.state as VoiceState) || (msg.native_live ? 'listening' : 'unavailable'));
        } else if (t === 'fallback_notice') {
          setNativeLive(false);
          setVoiceState('unavailable');
          setStatusReason(String(msg.reason || 'Native Gemini Live unavailable.'));
          stopAudioCapture();
        } else if (t === 'state_change' && msg.state) {
          if (msg.state === 'speaking' || msg.state === 'listening') {
            setInterrupted(false);
          }
          setVoiceState(msg.state as VoiceState);
        } else if (t === 'playback_stop') {
          stopPlaybackImmediately();
          markInterrupted();
          if (typeof msg.playback_stop_ms === 'number' && typeof msg.speech_end_ms === 'number') {
            setMeasuredAckMs(Math.max(0, msg.playback_stop_ms - msg.speech_end_ms));
          }
        } else if (t === 'audio_end_ack') {
          if (typeof msg.ack_ms === 'number' && typeof msg.speech_end_ms === 'number') {
            setMeasuredAckMs(Math.max(0, msg.ack_ms - msg.speech_end_ms));
          }
        } else if (t === 'transcript_partial') {
          if (msg.role === 'user') {
            setUserCaption(String(msg.text || ''));
          } else {
            setAssistantCaption(String(msg.text || ''));
          }
        } else if (t === 'transcript_final') {
          const text = String(msg.text || '');
          if (msg.role === 'user') {
            setUserCaption(text);
            setEditableCaption(text);
            onUserTranscriptFinal?.(text);
          } else {
            setAssistantCaption(text);
            onAssistantTranscriptFinal?.(text);
          }
        } else if (t === 'proposal_readback') {
          setVoiceState('awaiting_approval');
          onProposalReadback?.(msg);
        } else if (t === 'proposal_readback_invalidated') {
          stopPlaybackImmediately();
          markInterrupted();
          setStatusReason(
            String(msg.reason || 'Proposal readback interrupted; repeat readback before confirming on screen.')
          );
          onConfirmationFeedback?.({
            accepted: false,
            intent: 'rejected',
            reason: String(msg.reason || 'Proposal readback interrupted'),
            transcript: '',
            requiresOnScreenApproval: false,
          });
        } else if (t === 'confirmation_result') {
          if (typeof msg.ack_ms === 'number' && typeof msg.speech_end_ms === 'number') {
            setMeasuredAckMs(Math.max(0, msg.ack_ms - msg.speech_end_ms));
          }
          onConfirmationFeedback?.({
            accepted: Boolean(msg.accepted),
            intent: String(msg.intent || 'ambiguous'),
            reason: String(msg.reason || ''),
            transcript: String(msg.transcript || ''),
            requiresOnScreenApproval: Boolean(msg.requires_on_screen_approval ?? msg.accepted),
          });
        } else if (t === 'tool_started' || t === 'tool_completed' || t === 'tool_failed') {
          onToolEvent?.(msg);
        } else if (t === 'error') {
          if (msg.retryable === false) {
            manualStopRef.current = true;
          }
          setStatusReason(String(msg.message || 'Voice gateway error'));
          setVoiceState(msg.code === 'quota_exceeded' ? 'unavailable' : 'error');
        }
      } catch {
        // ignore malformed json
      }
    };

    ws.onclose = () => {
      stopAudioCapture();
      stopPlaybackImmediately();
      setNativeLive(false);
      if (manualStopRef.current || voiceStateRef.current === 'unavailable') {
        return;
      }
      if (reconnectCountRef.current < MAX_RECONNECT_ATTEMPTS) {
        reconnectCountRef.current += 1;
        setVoiceState('reconnecting');
        window.setTimeout(() => {
          if (!manualStopRef.current) {
            connectVoice();
          }
        }, 1200);
      } else {
        setVoiceState('stopped');
      }
    };

    ws.onerror = () => {
      setStatusReason('WebSocket connection error; continue in text mode or retry.');
    };
  }, [
    canUseVoice,
    effectiveLang,
    incidentId,
    markInterrupted,
    onAssistantTranscriptFinal,
    onConfirmationFeedback,
    onProposalReadback,
    onToolEvent,
    onUserTranscriptFinal,
    playPcm24kChunk,
    session,
    startAudioCapture,
    stopAudioCapture,
    stopPlaybackImmediately,
  ]);

  const sendConfirmTranscript = () => {
    if (!editableCaption.trim() || !wsRef.current || wsRef.current.readyState !== WebSocket.OPEN) {
      return;
    }
    wsRef.current.send(
      JSON.stringify({
        type: 'confirm_speech',
        transcript: editableCaption.trim(),
        proposal_id: pendingProposal?.proposal_id,
        challenge_id: pendingProposal?.challenge_id,
        speech_end_ms: Date.now(),
      })
    );
  };

  const isActive =
    voiceState === 'connecting' ||
    voiceState === 'listening' ||
    voiceState === 'investigating' ||
    voiceState === 'speaking' ||
    voiceState === 'awaiting_approval' ||
    voiceState === 'reconnecting';

  const statusPillCls =
    displayStatus === 'Listening'
      ? 'bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border-[var(--cc-success-border)]'
      : displayStatus === 'Speaking' || displayStatus === 'Investigating' || displayStatus === 'Connecting'
        ? 'bg-[var(--cc-accent-soft)] text-[var(--cc-accent-fg)] border-[var(--cc-accent-border)]'
        : displayStatus === 'Interrupted'
          ? 'bg-[var(--cc-warning-soft)] text-[var(--cc-warning-fg)] border-[var(--cc-warning-border)]'
          : displayStatus === 'Disconnected'
            ? 'bg-[var(--cc-surface-alt)] text-[var(--cc-text-muted)] border-[var(--cc-border)]'
            : 'bg-[var(--cc-surface)] text-[var(--cc-text-secondary)] border-[var(--cc-border)]';

  const selectId = `voice-lang-select-${variant}`;

  return (
    <div className={variant === 'hero' ? 'w-full flex flex-col items-center gap-4' : 'space-y-2'}>
      <div className="sr-only" aria-live="polite">
        {liveStatusAnnouncement}
      </div>

      {variant === 'hero' ? (
        <div className="flex flex-col items-center gap-3 text-center">
          <VoiceOrb
            status={displayStatus}
            rmsLevel={rmsLevel}
            muted={muted}
            size="lg"
            disabled={!isActive && !canUseVoice}
            onClick={() => (isActive ? stopSession('stopped') : connectVoice())}
            ariaLabel={
              isActive
                ? `Stop live voice session (currently ${displayStatus})`
                : `Start live voice session (currently ${displayStatus})`
            }
          />

          <div className="inline-flex flex-wrap items-center justify-center gap-2">
            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-full border text-xs font-medium ${statusPillCls}`}
            >
              <span
                aria-hidden="true"
                className={`w-1.5 h-1.5 rounded-full ${
                  displayStatus === 'Listening'
                    ? 'bg-[var(--cc-success)]'
                    : displayStatus === 'Disconnected'
                      ? 'bg-[var(--cc-text-muted)]'
                      : displayStatus === 'Interrupted'
                        ? 'bg-[var(--cc-warning)]'
                        : 'bg-[var(--cc-accent-fg)]'
                }`}
              />
              <span>{displayStatus}</span>
              {nativeLive && <span className="font-mono text-[10px] opacity-80">· Gemini Live</span>}
            </span>

            {!isActive ? (
              <button
                type="button"
                onClick={connectVoice}
                disabled={!canUseVoice}
                className="min-h-[36px] inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-full bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold transition-colors disabled:opacity-40"
              >
                <Mic className="w-3.5 h-3.5" aria-hidden="true" />
                <span>Start Voice</span>
              </button>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => setMuted((m) => !m)}
                  aria-pressed={muted}
                  className="min-h-[36px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-[var(--cc-surface)] hover:bg-[var(--cc-surface-alt)] text-[var(--cc-text)] border border-[var(--cc-border)] text-xs font-medium"
                >
                  {muted ? (
                    <MicOff className="w-3.5 h-3.5 text-[var(--cc-warning-fg)]" aria-hidden="true" />
                  ) : (
                    <Mic className="w-3.5 h-3.5 text-[var(--cc-success-fg)]" aria-hidden="true" />
                  )}
                  <span>{muted ? 'Unmute' : 'Mute'}</span>
                </button>
                {(voiceState === 'speaking' || activeSourcesRef.current.size > 0) && (
                  <button
                    type="button"
                    onClick={sendBargeIn}
                    className="min-h-[36px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] text-[var(--cc-warning-fg)] text-xs font-semibold"
                  >
                    <VolumeX className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Interrupt</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => stopSession('stopped')}
                  className="min-h-[36px] inline-flex items-center gap-1.5 px-3 py-1.5 rounded-full bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-[var(--cc-danger-fg)] text-xs font-semibold"
                >
                  <Square className="w-3 h-3" aria-hidden="true" />
                  <span>End</span>
                </button>
              </>
            )}

            <label htmlFor={selectId} className="sr-only">
              Voice Language
            </label>
            <select
              id={selectId}
              value={effectiveLang}
              onChange={(e) => setEffectiveLang(e.target.value)}
              className="min-h-[36px] px-2.5 py-1 rounded-full bg-[var(--cc-surface)] border border-[var(--cc-border)] text-xs text-[var(--cc-text-secondary)]"
            >
              {LANGUAGE_OPTIONS.map((opt) => (
                <option key={opt.value || 'auto'} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      ) : (
        /* Docked single-line bar inside active incident conversation */
        <div className="rounded-xl border border-[var(--cc-border)] bg-[var(--cc-surface)] px-3 py-2 flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5 flex-wrap">
            <VoiceOrb
              status={displayStatus}
              rmsLevel={rmsLevel}
              muted={muted}
              size="sm"
              disabled={!isActive && !canUseVoice}
              onClick={() => (isActive ? stopSession('stopped') : connectVoice())}
              ariaLabel={isActive ? 'Stop voice session' : 'Start voice session'}
            />

            <span
              className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full border text-[11px] font-medium ${statusPillCls}`}
            >
              <span>{displayStatus}</span>
              {nativeLive && <span className="font-mono opacity-80">· Live</span>}
            </span>

            {!isActive ? (
              <button
                type="button"
                onClick={connectVoice}
                disabled={!canUseVoice}
                className="min-h-[36px] inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold transition-colors disabled:opacity-40"
              >
                <Mic className="w-3.5 h-3.5" aria-hidden="true" />
                <span>Voice Call</span>
              </button>
            ) : (
              <>
                <button
                  type="button"
                  onClick={() => setMuted((m) => !m)}
                  aria-pressed={muted}
                  className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-[var(--cc-text)] text-xs font-medium"
                >
                  {muted ? (
                    <MicOff className="w-3.5 h-3.5 text-[var(--cc-warning-fg)]" aria-hidden="true" />
                  ) : (
                    <Mic className="w-3.5 h-3.5 text-[var(--cc-success-fg)]" aria-hidden="true" />
                  )}
                  <span>{muted ? 'Unmute' : 'Mute'}</span>
                </button>
                {(voiceState === 'speaking' || activeSourcesRef.current.size > 0) && (
                  <button
                    type="button"
                    onClick={sendBargeIn}
                    className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] text-[var(--cc-warning-fg)] text-xs font-semibold"
                  >
                    <VolumeX className="w-3.5 h-3.5" aria-hidden="true" />
                    <span>Interrupt</span>
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => stopSession('stopped')}
                  className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-danger-soft)] border border-[var(--cc-danger-border)] text-[var(--cc-danger-fg)] text-xs font-semibold"
                >
                  <Square className="w-3 h-3" aria-hidden="true" />
                  <span>Stop</span>
                </button>
              </>
            )}
          </div>

          <div className="flex items-center gap-2 flex-wrap">
            {measuredAckMs !== null && (
              <span className="text-[11px] font-mono text-[var(--cc-text-muted)] px-2 py-0.5 rounded bg-[var(--cc-surface-alt)] border border-[var(--cc-border)]">
                Ack {measuredAckMs}ms
              </span>
            )}
            <label htmlFor={selectId} className="sr-only">
              Voice Language
            </label>
            <select
              id={selectId}
              value={effectiveLang}
              onChange={(e) => setEffectiveLang(e.target.value)}
              className="min-h-[34px] px-2 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text-secondary)]"
            >
              {LANGUAGE_OPTIONS.map((opt) => (
                <option key={opt.value || 'auto'} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          </div>
        </div>
      )}

      {(statusReason || micPermissionDenied) && (
        <div className="w-full p-2.5 rounded-xl bg-[var(--cc-warning-soft)] border border-[var(--cc-warning-border)] text-xs text-[var(--cc-warning-fg)] flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" aria-hidden="true" />
          <div className="space-y-0.5">
            <div>{statusReason}</div>
            {micPermissionDenied && (
              <div className="text-[var(--cc-text-secondary)]">
                Allow Microphone access in your browser address bar to retry, or continue typing below.
              </div>
            )}
          </div>
        </div>
      )}

      {(userCaption || assistantCaption) && (
        <div className="w-full space-y-2 text-xs bg-[var(--cc-surface)] p-3 rounded-xl border border-[var(--cc-border)]">
          {userCaption && (
            <div>
              <span className="font-mono text-[var(--cc-accent-fg)] font-semibold">You: </span>
              <span className="text-[var(--cc-text)]">{userCaption}</span>
            </div>
          )}
          {assistantCaption && (
            <div aria-live="polite">
              <span className="font-mono text-[var(--cc-success-fg)] font-semibold">CauseCall: </span>
              <span className="text-[var(--cc-text)]">{assistantCaption}</span>
            </div>
          )}
          {editableCaption && (
            <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-[var(--cc-border)]">
              <label htmlFor={`voice-caption-correct-${variant}`} className="text-[11px] text-[var(--cc-text-muted)]">
                Transcript:
              </label>
              <input
                id={`voice-caption-correct-${variant}`}
                value={editableCaption}
                onChange={(e) => setEditableCaption(e.target.value)}
                className="flex-1 min-w-[180px] min-h-[34px] px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] border border-[var(--cc-border)] text-xs text-[var(--cc-text)]"
              />
              {pendingProposal && wsRef.current?.readyState === WebSocket.OPEN && (
                <button
                  type="button"
                  onClick={sendConfirmTranscript}
                  className="min-h-[34px] inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-[var(--cc-success-soft)] text-[var(--cc-success-fg)] border border-[var(--cc-success-border)] font-medium"
                >
                  <Check className="w-3.5 h-3.5" aria-hidden="true" />
                  Check Readback Phrase
                </button>
              )}
              {onFallbackToText && (
                <button
                  type="button"
                  onClick={() => onFallbackToText(editableCaption)}
                  className="min-h-[34px] px-2.5 py-1 rounded-lg bg-[var(--cc-surface-alt)] hover:bg-[var(--cc-surface-elevated)] text-[var(--cc-text)] border border-[var(--cc-border)]"
                >
                  Copy to Text Composer
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
};
