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

export interface VoiceTranscriptEvent {
  type: 'transcript_partial' | 'transcript_final';
  role: 'user' | 'assistant';
  text: string;
  utterance_id?: string;
  turn_id?: string;
  stream_id?: string;
  state?: string;
  interrupted?: boolean;
  ts?: string;
}

export interface VoiceLiveBarProps {
  session: DemoSessionInfo | null;
  incidentId?: string | null;
  stateSyncKey?: string;
  pendingProposal?: ProposalRecord | null;
  voiceStatusInfo: VoiceLiveStatusInfo | null;
  languageHint?: string;
  variant?: 'hero' | 'dock';
  investigatingExternal?: boolean;
  onLanguageHintChange?: (lang: string) => void;
  onTranscriptEvent?: (evt: VoiceTranscriptEvent) => void;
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
  onSessionBudget?: (budget: Record<string, any>) => void;
  onInvestigationUpdated?: (evt: Record<string, any>) => void;
  onFallbackToText?: (correctedText: string) => void;
  onMicDenied?: () => void;
  onAuthRequired?: () => void;
}

const VOICE_LANG_STORAGE_KEY = 'causecall_voice_lang';

const LANGUAGE_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '', label: 'Auto (EN / HI / TE)' },
  { value: 'en', label: 'English' },
  { value: 'hi', label: 'Hindi' },
  { value: 'te', label: 'Telugu' },
  { value: 'hinglish', label: 'Hinglish' },
  { value: 'tenglish', label: 'Tenglish' },
];

const PERMANENT_WS_CLOSE_REASONS = new Set([
  'origin_rejected',
  'auth_required',
  'session_expired',
  'voice_scope_denied',
  'tenant_mismatch',
  'voice_disabled',
  'quota_exceeded',
  'incident_not_found',
  'active_lease_exists',
]);

const CLOSE_REASON_MESSAGES: Record<string, string> = {
  origin_rejected: 'Voice WebSocket blocked due to origin mismatch.',
  auth_required: 'Session authentication required before starting Live voice.',
  session_expired: 'Session expired. Start a new session to use Live voice.',
  voice_scope_denied: 'Guest read-only sessions cannot open Live voice.',
  tenant_mismatch: 'Session tenant mismatch on voice connection.',
  voice_disabled: 'Live voice is currently paused by administrator policy.',
  quota_exceeded: 'Voice quota exhausted for this session or daily allowance.',
  incident_not_found: 'Selected incident was not found in your active session.',
  active_lease_exists: 'Another Live voice connection is already active for this session.',
};

const MAX_RECONNECT_ATTEMPTS = 2;

export const VoiceLiveBar: React.FC<VoiceLiveBarProps> = ({
  session,
  incidentId,
  stateSyncKey,
  pendingProposal,
  voiceStatusInfo,
  languageHint: controlledLang,
  variant = 'dock',
  investigatingExternal = false,
  onLanguageHintChange,
  onTranscriptEvent,
  onUserTranscriptFinal,
  onAssistantTranscriptFinal,
  onProposalReadback,
  onConfirmationFeedback,
  onVoiceStateChange,
  onToolEvent,
  onSessionBudget,
  onInvestigationUpdated,
  onFallbackToText,
  onMicDenied,
  onAuthRequired,
}) => {
  const [voiceState, setVoiceState] = useState<VoiceState>(
    voiceStatusInfo && !voiceStatusInfo.native_live_configured ? 'unavailable' : 'ready'
  );
  const [nativeLive, setNativeLive] = useState<boolean>(false);
  const [muted, setMuted] = useState(false);
  const [interrupted, setInterrupted] = useState(false);
  const [rmsLevel, setRmsLevel] = useState(0);
  const [localLang, setLocalLang] = useState(() => {
    if (controlledLang !== undefined) return controlledLang;
    try {
      return window.sessionStorage.getItem(VOICE_LANG_STORAGE_KEY) || '';
    } catch {
      return '';
    }
  });
  const [hasMicStream, setHasMicStream] = useState(false);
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
    try {
      window.sessionStorage.setItem(VOICE_LANG_STORAGE_KEY, next);
    } catch {
      // ignore storage errors
    }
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
  const sessionReadyRef = useRef(false);
  const connGenRef = useRef(0);
  const reconnectTimerRef = useRef<number | null>(null);
  const interruptTimerRef = useRef<number | null>(null);
  const highRmsFramesRef = useRef(0);
  const wsConnectStartRef = useRef<number | null>(null);
  const firstAudioRecordedRef = useRef(false);
  const syncSignature = stateSyncKey || (incidentId || '');
  const lastSyncedSignatureRef = useRef<string>(syncSignature);
  const prevSessionIdRef = useRef<string | undefined>(session?.session_id);
  const onVoiceStateChangeRef = useRef(onVoiceStateChange);
  const connectVoiceRef = useRef<() => Promise<void>>(async () => {});

  useEffect(() => {
    onVoiceStateChangeRef.current = onVoiceStateChange;
  }, [onVoiceStateChange]);

  useEffect(() => {
    if (lastSyncedSignatureRef.current === syncSignature) return;
    if (wsRef.current && wsRef.current.readyState === WebSocket.OPEN && sessionReadyRef.current) {
      lastSyncedSignatureRef.current = syncSignature;
      wsRef.current.send(
        JSON.stringify({
          type: 'session_init',
          incident_id: incidentId || undefined,
          language_hint: effectiveLang || undefined,
        })
      );
    }
  }, [effectiveLang, incidentId, syncSignature]);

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
    onVoiceStateChangeRef.current?.(voiceState, nativeLive);
    setLiveStatusAnnouncement(`Voice status: ${displayStatus}`);
  }, [voiceState, nativeLive, displayStatus]);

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

    const usableSamples = Math.floor(rawBuffer.byteLength / 2);
    if (usableSamples <= 0) return;
    const int16 = new Int16Array(rawBuffer, 0, usableSamples);
    const float32 = new Float32Array(int16.length);
    for (let i = 0; i < int16.length; i++) {
      float32[i] = int16[i] / 32768;
    }
    const audioBuf = ctx.createBuffer(1, float32.length, 24000);
    audioBuf.copyToChannel(float32, 0);

    const src = ctx.createBufferSource();
    src.buffer = audioBuf;
    src.connect(ctx.destination);

    const isFreshBurst =
      activeSourcesRef.current.size === 0 &&
      (nextPlayTimeRef.current === 0 || ctx.currentTime - nextPlayTimeRef.current > 0.25);
    const startAt = isFreshBurst
      ? ctx.currentTime + 0.06
      : Math.max(ctx.currentTime + 0.025, nextPlayTimeRef.current);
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
    setHasMicStream(false);
    setRmsLevel(0);
  }, []);

  const stopSession = useCallback(
    (finalState: VoiceState = 'stopped') => {
      manualStopRef.current = true;
      sessionReadyRef.current = false;
      connGenRef.current += 1;
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
        reconnectTimerRef.current = null;
      }
      setInterrupted(false);
      stopAudioCapture();
      stopPlaybackImmediately();
      if (wsRef.current) {
        try {
          if (wsRef.current.readyState === WebSocket.OPEN) {
            wsRef.current.send(JSON.stringify({ type: 'audio_end', speech_end_ms: Date.now() }));
          }
          wsRef.current.close(1000, 'user_stopped');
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
    const nextSid = session?.session_id;
    if (prevSessionIdRef.current === nextSid) return;
    prevSessionIdRef.current = nextSid;
    reconnectCountRef.current = 0;
    const defaultUnavailable = Boolean(voiceStatusInfo && !voiceStatusInfo.native_live_configured);
    stopSession(defaultUnavailable ? 'unavailable' : 'ready');
    setStatusReason(defaultUnavailable ? voiceStatusInfo?.reason || null : null);
  }, [session?.session_id, stopSession, voiceStatusInfo]);

  useEffect(() => {
    return () => {
      if (interruptTimerRef.current !== null) {
        window.clearTimeout(interruptTimerRef.current);
      }
      if (reconnectTimerRef.current !== null) {
        window.clearTimeout(reconnectTimerRef.current);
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

  const attachStreamToWebSocket = useCallback(
    async (ws: WebSocket, stream: MediaStream, gen: number) => {
      if (connGenRef.current !== gen || ws.readyState !== WebSocket.OPEN) {
        return;
      }
      const AudioCtx = window.AudioContext || (window as any).webkitAudioContext;
      if (!AudioCtx) {
        setStatusReason('Web Audio API unavailable in this browser; continuing in text mode.');
        return;
      }
      const ctx = new AudioCtx();
      if (ctx.state === 'suspended') {
        ctx.resume().catch(() => {});
      }
      captureCtxRef.current = ctx;
      const source = ctx.createMediaStreamSource(stream);

      const forwardPcm = (buffer: ArrayBuffer, rms: number) => {
        const pct = Math.min(100, Math.round(rms * 320));
        setRmsLevel(mutedRef.current ? 0 : pct);
        if (
          mutedRef.current ||
          !sessionReadyRef.current ||
          ws.readyState !== WebSocket.OPEN ||
          connGenRef.current !== gen
        ) {
          return;
        }
        // Let Gemini Live's native hardware-aware VAD (START_OF_ACTIVITY_INTERRUPTS)
        // trigger real speech barge-in rather than local speaker-echo RMS spikes;
        // explicit manual interruption remains available via the Interrupt button.
        highRmsFramesRef.current = 0;
        if (buffer.byteLength <= 65536) {
          ws.send(buffer);
        }
      };

      if (ctx.audioWorklet) {
        try {
          await ctx.audioWorklet.addModule('/pcm-worklet.js');
          if (connGenRef.current !== gen) return;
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
      if (connGenRef.current !== gen || ctx.state === 'closed') {
        return;
      }

      const proc = ctx.createScriptProcessor(2048, 1, 1);
      let spPos = 0;
      proc.onaudioprocess = (e) => {
        const input = e.inputBuffer.getChannelData(0);
        const ratio = ctx.sampleRate / 16000;
        const samples: number[] = [];
        let sumSq = 0;
        let pos = spPos;
        while (pos < input.length) {
          const i0 = Math.floor(pos);
          const i1 = Math.min(i0 + 1, input.length - 1);
          const frac = pos - i0;
          const rawSample = input[i0] * (1 - frac) + input[i1] * frac;
          const s = Math.max(-1, Math.min(1, rawSample));
          sumSq += s * s;
          samples.push(s < 0 ? Math.round(s * 32768) : Math.round(s * 32767));
          pos += ratio;
        }
        spPos = pos - input.length;
        if (samples.length > 0) {
          const pcm = new Int16Array(samples);
          forwardPcm(pcm.buffer, Math.sqrt(sumSq / samples.length));
        }
      };
      source.connect(proc);
      proc.connect(ctx.destination);
      scriptNodeRef.current = proc;
    },
    [markInterrupted, stopPlaybackImmediately]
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
    if (session.quota_voice_seconds_remaining <= 0) {
      setStatusReason('Voice quota exhausted for this session; continue using text below.');
      setVoiceState('quota_exhausted');
      return;
    }

    if (reconnectTimerRef.current !== null) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = null;
    }
    if (wsRef.current) {
      try {
        wsRef.current.close(1000, 'reconnect_replaced');
      } catch {
        // ignore
      }
      wsRef.current = null;
    }
    manualStopRef.current = false;
    sessionReadyRef.current = false;
    const gen = ++connGenRef.current;
    setInterrupted(false);
    setStatusReason(null);
    setMeasuredAckMs(null);

    // Pre-create & resume playback AudioContext directly from user gesture so autoplay never stalls audio
    const PlayAudioCtx = window.AudioContext || (window as any).webkitAudioContext;
    if (PlayAudioCtx) {
      if (!playCtxRef.current || playCtxRef.current.state === 'closed') {
        playCtxRef.current = new PlayAudioCtx({ sampleRate: 24000 });
        nextPlayTimeRef.current = playCtxRef.current.currentTime;
      } else if (playCtxRef.current.state === 'suspended') {
        playCtxRef.current.resume().catch(() => {});
      }
    }

    // 1. Acquire microphone directly from the explicit user gesture BEFORE opening WebSocket
    let stream = streamRef.current;
    if (!stream || stream.getTracks().every((t) => t.readyState === 'ended')) {
      if (!navigator.mediaDevices?.getUserMedia) {
        setMicPermissionDenied(true);
        setStatusReason('Microphone capture is unsupported in this browser; continuing in text mode below.');
        setVoiceState('error');
        onMicDenied?.();
        return;
      }
      setVoiceState('requesting_mic');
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
        if (connGenRef.current !== gen) return;
        setMicPermissionDenied(true);
        setStatusReason(
          'Microphone permission denied. Switched to immediate text mode — enable mic access and retry.'
        );
        setVoiceState('error');
        onMicDenied?.();
        return;
      }
      if (connGenRef.current !== gen) {
        stream.getTracks().forEach((t) => t.stop());
        return;
      }
      streamRef.current = stream;
      setHasMicStream(true);
      setMicPermissionDenied(false);
    }

    // 2. Open authenticated WebSocket
    setVoiceState('connecting');
    wsConnectStartRef.current = performance.now();
    firstAudioRecordedRef.current = false;
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:';
    const qs = new URLSearchParams({ session_id: session.session_id });
    if (incidentId) qs.set('incident_id', incidentId);
    if (effectiveLang) qs.set('language_hint', effectiveLang);
    const ws = new WebSocket(`${proto}//${window.location.host}/api/voice/live?${qs.toString()}`);
    ws.binaryType = 'arraybuffer';
    wsRef.current = ws;

    ws.onopen = async () => {
      if (connGenRef.current !== gen) {
        ws.close(1000, 'stale_socket');
        return;
      }
      if (wsConnectStartRef.current !== null) {
        const ms = Math.max(1, Math.round(performance.now() - wsConnectStartRef.current));
        setMeasuredAckMs((prev) => prev ?? ms);
      }
      if (stream) {
        await attachStreamToWebSocket(ws, stream, gen);
      }
    };

    ws.onmessage = (evt) => {
      if (connGenRef.current !== gen) return;
      if (evt.data instanceof ArrayBuffer) {
        if (!firstAudioRecordedRef.current && wsConnectStartRef.current !== null) {
          firstAudioRecordedRef.current = true;
          const ms = Math.max(1, Math.round(performance.now() - wsConnectStartRef.current));
          setMeasuredAckMs((prev) => prev ?? ms);
        }
        playPcm24kChunk(evt.data);
        return;
      }
      if (typeof evt.data !== 'string') return;
      try {
        const msg = JSON.parse(evt.data) as Record<string, any>;
        const t = String(msg.type || '');
        if (t === 'session_ready') {
          sessionReadyRef.current = true;
          if (msg.native_live) {
            reconnectCountRef.current = 0;
          }
          setInterrupted(false);
          setNativeLive(Boolean(msg.native_live));
          setVoiceState((msg.state as VoiceState) || (msg.native_live ? 'listening' : 'unavailable'));
          if (lastSyncedSignatureRef.current !== syncSignature && ws.readyState === WebSocket.OPEN) {
            lastSyncedSignatureRef.current = syncSignature;
            ws.send(
              JSON.stringify({
                type: 'session_init',
                incident_id: incidentId || undefined,
                language_hint: effectiveLang || undefined,
              })
            );
          }
        } else if (t === 'session_recovered') {
          sessionReadyRef.current = true;
          reconnectCountRef.current = 0;
          setStatusReason(null);
          setInterrupted(false);
          if (typeof msg.native_live === 'boolean') {
            setNativeLive(msg.native_live);
          }
          if (msg.state) {
            setVoiceState(msg.state as VoiceState);
          } else if (msg.pending_proposal) {
            setVoiceState('awaiting_approval');
          }
        } else if (t === 'fallback_notice') {
          sessionReadyRef.current = false;
          manualStopRef.current = true;
          voiceStateRef.current = 'unavailable';
          setNativeLive(false);
          setVoiceState('unavailable');
          setStatusReason(String(msg.reason || 'Native Gemini Live unavailable.'));
          stopAudioCapture();
          stopPlaybackImmediately();
          try {
            ws.close(1000, 'fallback_unavailable');
          } catch {
            // ignore
          }
          if (wsRef.current === ws) {
            wsRef.current = null;
          }
        } else if (t === 'state_change' && msg.state) {
          if (msg.state === 'speaking') {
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
          const text = String(msg.text || '');
          const role = msg.role === 'user' ? 'user' : 'assistant';
          if (role === 'user') {
            setUserCaption(text);
          } else {
            setAssistantCaption(text);
          }
          onTranscriptEvent?.({
            type: 'transcript_partial',
            role,
            text,
            utterance_id: msg.utterance_id ? String(msg.utterance_id) : undefined,
            turn_id: msg.turn_id ? String(msg.turn_id) : undefined,
            stream_id: msg.stream_id ? String(msg.stream_id) : undefined,
            state: String(msg.state || 'partial'),
            interrupted: Boolean(msg.interrupted),
            ts: new Date().toISOString(),
          });
        } else if (t === 'transcript_final') {
          const text = String(msg.text || '');
          const role = msg.role === 'user' ? 'user' : 'assistant';
          if (role === 'user') {
            setUserCaption(text);
            setEditableCaption(text);
            onUserTranscriptFinal?.(text);
          } else {
            setAssistantCaption(text);
            onAssistantTranscriptFinal?.(text);
          }
          onTranscriptEvent?.({
            type: 'transcript_final',
            role,
            text,
            utterance_id: msg.utterance_id ? String(msg.utterance_id) : undefined,
            turn_id: msg.turn_id ? String(msg.turn_id) : undefined,
            stream_id: msg.stream_id ? String(msg.stream_id) : undefined,
            state: String(msg.state || 'final'),
            interrupted: Boolean(msg.interrupted),
            ts: new Date().toISOString(),
          });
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
        } else if (t === 'session_budget') {
          onSessionBudget?.(msg);
        } else if (t === 'investigation_updated') {
          onInvestigationUpdated?.(msg);
        } else if (t === 'error') {
          if (msg.retryable === false || msg.code === 'quota_exceeded') {
            manualStopRef.current = true;
            sessionReadyRef.current = false;
            stopAudioCapture();
            stopPlaybackImmediately();
            setNativeLive(false);
            try {
              ws.close(1000, String(msg.code || 'fatal_error').slice(0, 40));
            } catch {
              // ignore
            }
            if (wsRef.current === ws) {
              wsRef.current = null;
            }
          }
          setStatusReason(String(msg.message || 'Voice gateway error'));
          setVoiceState(msg.code === 'quota_exceeded' ? 'quota_exhausted' : 'error');
        }
      } catch {
        // ignore malformed json
      }
    };

    ws.onclose = (evt) => {
      if (connGenRef.current !== gen) return;
      if (wsRef.current === ws) {
        wsRef.current = null;
      }
      connGenRef.current += 1;
      sessionReadyRef.current = false;
      stopAudioCapture();
      stopPlaybackImmediately();
      setNativeLive(false);
      const reasonCode = (evt.reason || '').trim();
      if (reasonCode && PERMANENT_WS_CLOSE_REASONS.has(reasonCode)) {
        manualStopRef.current = true;
        setStatusReason(CLOSE_REASON_MESSAGES[reasonCode] || `Voice closed (${reasonCode}).`);
        setVoiceState(reasonCode === 'quota_exceeded' ? 'quota_exhausted' : 'error');
        if (reasonCode === 'auth_required' || reasonCode === 'session_expired') {
          onAuthRequired?.();
        }
        return;
      }
      if (manualStopRef.current || voiceStateRef.current === 'unavailable' || voiceStateRef.current === 'quota_exhausted') {
        return;
      }
      if (reconnectCountRef.current < MAX_RECONNECT_ATTEMPTS) {
        reconnectCountRef.current += 1;
        setVoiceState('reconnecting');
        reconnectTimerRef.current = window.setTimeout(() => {
          reconnectTimerRef.current = null;
          if (!manualStopRef.current && connGenRef.current === gen) {
            void connectVoiceRef.current();
          }
        }, 1200);
      } else {
        setStatusReason((prev) => prev || 'Voice connection closed after retry limit; continue in text or retry.');
        setVoiceState('error');
      }
    };

    ws.onerror = () => {
      if (connGenRef.current !== gen) return;
      setStatusReason((prev) => prev || 'WebSocket connection error; check mic/network or continue in text mode.');
    };
  }, [
    attachStreamToWebSocket,
    canUseVoice,
    effectiveLang,
    incidentId,
    markInterrupted,
    onAssistantTranscriptFinal,
    onAuthRequired,
    onConfirmationFeedback,
    onInvestigationUpdated,
    onMicDenied,
    onProposalReadback,
    onSessionBudget,
    onToolEvent,
    onTranscriptEvent,
    onUserTranscriptFinal,
    playPcm24kChunk,
    session,
    stopAudioCapture,
    stopPlaybackImmediately,
  ]);

  useEffect(() => {
    connectVoiceRef.current = connectVoice;
  }, [connectVoice]);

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

  const isConnecting =
    voiceState === 'requesting_mic' ||
    voiceState === 'connecting' ||
    voiceState === 'reconnecting';
  const isActive =
    isConnecting ||
    voiceState === 'listening' ||
    voiceState === 'investigating' ||
    voiceState === 'speaking' ||
    voiceState === 'awaiting_approval';
  const showMuteControl = isActive && !isConnecting && hasMicStream && nativeLive;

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
            disabled={
              !isActive &&
              (!canUseVoice || voiceState === 'quota_exhausted' || voiceState === 'unavailable')
            }
            onClick={() => {
              if (isActive) {
                stopSession('stopped');
              } else {
                reconnectCountRef.current = 0;
                connectVoice();
              }
            }}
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
                onClick={() => {
                  reconnectCountRef.current = 0;
                  connectVoice();
                }}
                disabled={!canUseVoice || voiceState === 'quota_exhausted' || voiceState === 'unavailable'}
                className="min-h-[36px] inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-full bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold transition-colors disabled:opacity-40"
              >
                <Mic className="w-3.5 h-3.5" aria-hidden="true" />
                <span>{voiceState === 'error' ? 'Retry Voice' : 'Start Voice'}</span>
              </button>
            ) : (
              <>
                {showMuteControl && (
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
                )}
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
                  <span>{isConnecting ? 'Cancel Connection' : 'End'}</span>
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
              disabled={(!isActive && (!canUseVoice || voiceState === 'quota_exhausted' || voiceState === 'unavailable'))}
              onClick={() => {
                if (isActive) {
                  stopSession('stopped');
                } else {
                  reconnectCountRef.current = 0;
                  connectVoice();
                }
              }}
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
                onClick={() => {
                  reconnectCountRef.current = 0;
                  connectVoice();
                }}
                disabled={!canUseVoice || voiceState === 'quota_exhausted' || voiceState === 'unavailable'}
                className="min-h-[36px] inline-flex items-center gap-1.5 px-3 py-1 rounded-lg bg-[var(--cc-accent)] hover:bg-[var(--cc-accent-hover)] text-white text-xs font-semibold transition-colors disabled:opacity-40"
              >
                <Mic className="w-3.5 h-3.5" aria-hidden="true" />
                <span>{voiceState === 'error' ? 'Retry Voice' : 'Voice Call'}</span>
              </button>
            ) : (
              <>
                {showMuteControl && (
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
                )}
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
                  <span>{isConnecting ? 'Cancel' : 'Stop'}</span>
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

      {(variant === 'hero' ? Boolean(userCaption || assistantCaption || editableCaption) : Boolean(editableCaption && !nativeLive && onFallbackToText)) && (
        <div className="w-full space-y-2 text-xs bg-[var(--cc-surface)] p-2.5 rounded-xl border border-[var(--cc-border)]">
          {variant === 'hero' && userCaption && (
            <div>
              <span className="font-mono text-[var(--cc-accent-fg)] font-semibold">You: </span>
              <span className="text-[var(--cc-text)]">{userCaption}</span>
            </div>
          )}
          {variant === 'hero' && assistantCaption && (
            <div aria-live="polite">
              <span className="font-mono text-[var(--cc-success-fg)] font-semibold">CauseCall: </span>
              <span className="text-[var(--cc-text)]">{assistantCaption}</span>
            </div>
          )}
          {editableCaption && (variant === 'hero' || !nativeLive) && (
            <div className="flex flex-wrap items-center gap-2">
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
