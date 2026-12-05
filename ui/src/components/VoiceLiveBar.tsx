import React, { useCallback, useEffect, useRef, useState } from 'react';
import { DemoSessionInfo, ProposalRecord, VoiceState } from '../contracts';
import { VoiceLiveStatusInfo } from '../api';
import {
  AlertTriangle,
  Check,
  Mic,
  MicOff,
  Radio,
  Square,
  Volume2,
  VolumeX,
  WifiOff,
} from 'lucide-react';

export interface VoiceLiveBarProps {
  session: DemoSessionInfo | null;
  incidentId?: string | null;
  pendingProposal?: ProposalRecord | null;
  voiceStatusInfo: VoiceLiveStatusInfo | null;
  languageHint?: string;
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

const VOICE_STATE_LABELS: Record<VoiceState, string> = {
  ready: 'Ready',
  connecting: 'Connecting',
  listening: 'Listening',
  investigating: 'Investigating',
  speaking: 'Speaking',
  awaiting_approval: 'Awaiting approval',
  reconnecting: 'Reconnecting',
  error: 'Error',
  stopped: 'Stopped',
  unavailable: 'Unavailable',
};

const MAX_RECONNECT_ATTEMPTS = 2;

export const VoiceLiveBar: React.FC<VoiceLiveBarProps> = ({
  session,
  incidentId,
  pendingProposal,
  voiceStatusInfo,
  languageHint: controlledLang,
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

  useEffect(() => {
    mutedRef.current = muted;
  }, [muted]);

  useEffect(() => {
    voiceStateRef.current = voiceState;
    onVoiceStateChange?.(voiceState, nativeLive);
    setLiveStatusAnnouncement(`Voice status: ${VOICE_STATE_LABELS[voiceState]}`);
  }, [voiceState, nativeLive, onVoiceStateChange]);

  useEffect(() => {
    if (voiceStatusInfo && !voiceStatusInfo.native_live_configured && voiceState === 'ready') {
      setVoiceState('unavailable');
      setNativeLive(false);
      setStatusReason(
        voiceStatusInfo.reason ||
          'Native Gemini Live unavailable; use text composer below.'
      );
    }
  }, [voiceStatusInfo, voiceState]);

  // Immediately stop all queued/playing 24kHz PCM AudioBufferSourceNodes
  const stopPlaybackImmediately = useCallback(() => {
    activeSourcesRef.current.forEach((src) => {
      try {
        src.stop();
        src.disconnect();
      } catch {
        // node may already be stopped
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
      stopSession('stopped');
      if (playCtxRef.current) {
        playCtxRef.current.close().catch(() => {});
        playCtxRef.current = null;
      }
    };
  }, [stopSession]);

  const sendBargeIn = useCallback(() => {
    stopPlaybackImmediately();
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN) {
      wsRef.current.send(JSON.stringify({ type: 'barge_in', speech_end_ms: Date.now() }));
    }
    if (nativeLive) {
      setVoiceState('listening');
    }
  }, [nativeLive, stopPlaybackImmediately]);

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
          'Microphone permission denied. Switched to immediate text fallback — type your message below or allow mic access and retry.'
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
        // Client-side barge-in (debounced): strong speech while assistant is speaking clears playback immediately
        const nowMs = Date.now();
        if (voiceStateRef.current === 'speaking' && rms > 0.08 && nowMs - lastBargeInAt >= 400) {
          lastBargeInAt = nowMs;
          stopPlaybackImmediately();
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
    [onMicDenied, stopPlaybackImmediately]
  );

  const canUseVoice = Boolean(
    session &&
      (session.role === 'reviewer' ||
        session.scopes?.some((s) => ['*', 'voice', 'voice:live'].includes(s.toLowerCase())))
  );

  const connectVoice = useCallback(async () => {
    if (!session) {
      setStatusReason('Session required before starting Live voice.');
      setVoiceState('error');
      return;
    }
    if (!canUseVoice) {
      setStatusReason('Guest read-only sessions cannot invoke Live voice. Start a Visitor or Reviewer session.');
      setVoiceState('unavailable');
      return;
    }

    manualStopRef.current = false;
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
          setNativeLive(Boolean(msg.native_live));
          setVoiceState((msg.state as VoiceState) || (msg.native_live ? 'listening' : 'unavailable'));
        } else if (t === 'fallback_notice') {
          setNativeLive(false);
          setVoiceState('unavailable');
          setStatusReason(String(msg.reason || 'Native Gemini Live unavailable.'));
          stopAudioCapture();
        } else if (t === 'state_change' && msg.state) {
          setVoiceState(msg.state as VoiceState);
        } else if (t === 'playback_stop') {
          stopPlaybackImmediately();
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
          setStatusReason(String(msg.reason || 'Proposal readback interrupted; repeat readback before approving on screen.'));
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
      setStatusReason('WebSocket connection error; use text input or retry.');
    };
  }, [
    canUseVoice,
    effectiveLang,
    incidentId,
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

  const stateBadgeStyle =
    voiceState === 'unavailable' || voiceState === 'error'
      ? 'bg-amber-950/90 text-amber-200 border-[#F59E0B]/50'
      : nativeLive
        ? 'bg-emerald-950/90 text-emerald-200 border-[#22C55E]/50'
        : 'bg-[#10151E] text-slate-200 border-[#2A3649]';

  return (
    <div className="rounded-xl border border-[#2A3649] bg-[#18212E] p-3 space-y-2.5">
      <div className="sr-only" aria-live="polite">
        {liveStatusAnnouncement}
      </div>

      {/* Main Voice Control Row */}
      <div className="flex flex-wrap items-center justify-between gap-2.5">
        <div className="flex items-center gap-2.5 flex-wrap">
          {!isActive ? (
            <button
              type="button"
              onClick={connectVoice}
              disabled={!canUseVoice}
              className="min-h-[44px] inline-flex items-center gap-2 px-3.5 py-2 rounded-lg bg-[#4F46E5] hover:bg-[#4338CA] text-white text-xs font-semibold transition-colors disabled:opacity-40"
            >
              <Mic className="w-4 h-4" aria-hidden="true" />
              <span>Start Live Voice</span>
            </button>
          ) : (
            <button
              type="button"
              onClick={() => stopSession('stopped')}
              className="min-h-[44px] inline-flex items-center gap-2 px-3.5 py-2 rounded-lg bg-[#DC2626] hover:bg-red-700 text-white text-xs font-semibold transition-colors"
            >
              <Square className="w-4 h-4" aria-hidden="true" />
              <span>Stop Voice</span>
            </button>
          )}

          {isActive && (
            <button
              type="button"
              onClick={() => setMuted((m) => !m)}
              aria-pressed={muted}
              className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-[#10151E] hover:bg-slate-800 text-slate-200 border border-[#2A3649] text-xs"
            >
              {muted ? <MicOff className="w-4 h-4 text-[#F59E0B]" aria-hidden="true" /> : <Mic className="w-4 h-4 text-[#22C55E]" aria-hidden="true" />}
              <span>{muted ? 'Unmute' : 'Mute'}</span>
            </button>
          )}

          {(voiceState === 'speaking' || activeSourcesRef.current.size > 0) && (
            <button
              type="button"
              onClick={sendBargeIn}
              className="min-h-[44px] inline-flex items-center gap-1.5 px-3 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-semibold"
            >
              <VolumeX className="w-4 h-4" aria-hidden="true" />
              <span>Interrupt (Barge-In)</span>
            </button>
          )}

          <span className={`inline-flex items-center gap-1.5 text-xs font-mono font-semibold px-2.5 py-1 rounded border ${stateBadgeStyle}`}>
            {voiceState === 'unavailable' ? (
              <WifiOff className="w-3.5 h-3.5 text-[#F59E0B]" aria-hidden="true" />
            ) : nativeLive ? (
              <Radio className="w-3.5 h-3.5 text-[#22C55E]" aria-hidden="true" />
            ) : (
              <Volume2 className="w-3.5 h-3.5 text-[#818CF8]" aria-hidden="true" />
            )}
            <span>
              {VOICE_STATE_LABELS[voiceState]} • {nativeLive ? 'Native Live' : 'Text Mode'}
            </span>
          </span>

          <label htmlFor="voice-lang-select" className="sr-only">
            Voice Language
          </label>
          <select
            id="voice-lang-select"
            value={effectiveLang}
            onChange={(e) => setEffectiveLang(e.target.value)}
            className="min-h-[36px] px-2 py-1 rounded-lg bg-[#10151E] border border-[#2A3649] text-xs text-slate-200"
          >
            {LANGUAGE_OPTIONS.map((opt) => (
              <option key={opt.value || 'auto'} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>

        {/* Real RMS Audio Level Meter & Measured Ack Latency */}
        <div className="flex items-center gap-2.5 flex-wrap" aria-label={`Microphone RMS level ${rmsLevel}%`}>
          {measuredAckMs !== null && (
            <span className="text-[11px] font-mono text-slate-300 px-2 py-0.5 rounded bg-[#10151E] border border-[#2A3649]">
              Ack: {measuredAckMs}ms
            </span>
          )}
          <span className="text-[11px] font-mono text-slate-300">Mic</span>
          <div className="w-20 h-2.5 rounded-full bg-[#10151E] border border-[#2A3649] overflow-hidden">
            <div
              className="h-full bg-[#22C55E] transition-[width] duration-75"
              style={{ width: `${rmsLevel}%` }}
            />
          </div>
          <span className="text-[11px] font-mono text-slate-300 w-8 text-right">{rmsLevel}%</span>
        </div>
      </div>

      {/* Synthetic-only & Raw Audio Egress Disclosure */}
      <div className="text-[11px] text-slate-300 flex flex-wrap items-center justify-between gap-2 bg-[#10151E] px-3 py-1.5 rounded-lg border border-[#2A3649]">
        <span>
          <strong>Synthetic data only:</strong> Audio streams to Gemini Live before text PII scrubbing; approvals always require on-screen confirmation.
        </span>
      </div>

      {/* Unavailable / Degraded / Mic Denied Guidance */}
      {(statusReason || micPermissionDenied) && (
        <div className="p-2.5 rounded-lg bg-amber-950/60 border border-[#F59E0B]/50 text-xs text-amber-200 flex items-start gap-2">
          <AlertTriangle className="w-4 h-4 text-[#F59E0B] shrink-0 mt-0.5" aria-hidden="true" />
          <div className="space-y-1">
            <div>{statusReason}</div>
            {micPermissionDenied && (
              <div className="text-slate-200">
                To enable mic: click the lock/tune icon in your browser address bar, set Microphone to Allow, and retry — or continue typing below.
              </div>
            )}
          </div>
        </div>
      )}

      {/* Live Captions + Transcript Review / Correction */}
      {(userCaption || assistantCaption) && (
        <div className="space-y-2 text-xs bg-[#10151E] p-2.5 rounded-lg border border-[#2A3649]">
          {userCaption && (
            <div>
              <span className="font-mono text-[#818CF8] font-semibold">You: </span>
              <span className="text-slate-100">{userCaption}</span>
            </div>
          )}
          {assistantCaption && (
            <div aria-live="polite">
              <span className="font-mono text-[#22C55E] font-semibold">CauseCall: </span>
              <span className="text-slate-100">{assistantCaption}</span>
            </div>
          )}
          {editableCaption && (
            <div className="flex flex-wrap items-center gap-2 pt-1 border-t border-[#2A3649]">
              <label htmlFor="voice-caption-correct" className="text-[11px] text-slate-300">
                Review / correct transcript:
              </label>
              <input
                id="voice-caption-correct"
                value={editableCaption}
                onChange={(e) => setEditableCaption(e.target.value)}
                className="flex-1 min-w-[180px] min-h-[36px] px-2.5 py-1 rounded bg-[#18212E] border border-[#2A3649] text-xs text-slate-100"
              />
              {pendingProposal && wsRef.current?.readyState === WebSocket.OPEN && (
                <button
                  type="button"
                  onClick={sendConfirmTranscript}
                  className="min-h-[36px] inline-flex items-center gap-1 px-2.5 py-1 rounded bg-[#18212E] hover:bg-slate-800 text-emerald-300 border border-[#22C55E]/40 font-medium"
                >
                  <Check className="w-3.5 h-3.5" aria-hidden="true" />
                  Check Readback Phrase
                </button>
              )}
              {onFallbackToText && (
                <button
                  type="button"
                  onClick={() => onFallbackToText(editableCaption)}
                  className="min-h-[36px] px-2.5 py-1 rounded bg-[#18212E] hover:bg-slate-800 text-slate-200 border border-[#2A3649]"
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
