/**
 * VoiceModeBar.tsx
 *
 * Full-duplex voice mode toggle bar.
 *
 * Features:
 *  - Live AudioContext waveform meter (CSS bar animation driven by AnalyserNode)
 *  - Automatic silence detection to end recording hands-free (1.5 s silence)
 *  - Manual stop button
 *  - Barge-in interrupt: clicking mic cancels active TTS playback
 *  - Calls POST /api/voice/transcribe (audio/webm) → onTranscript()
 *  - Calls POST /api/voice/speak → plays audio_base64 or falls back to
 *    window.speechSynthesis
 */

import React, {
  useCallback, useEffect, useRef, useState,
} from 'react';
import { Mic, MicOff, Volume2, VolumeX, Loader2 } from 'lucide-react';

export interface VoiceModeBarProps {
  onTranscript: (text: string, piiMaskedCount: number) => void;
  disabled?: boolean;
  /** Text to speak when the assistant produces a verdict */
  pendingBriefText?: string;
  onBriefSpoken?: () => void;
}

type VoiceState = 'idle' | 'recording' | 'processing' | 'speaking' | 'error';

const SILENCE_THRESHOLD = 10;      // RMS below this = silence
const SILENCE_DURATION_MS = 1500;  // stop after this many ms of silence
const MAX_RECORD_MS = 30_000;

async function transcribeApi(blob: Blob): Promise<{ text: string; pii_masked_count: number }> {
  const ab = await blob.arrayBuffer();
  const bytes = new Uint8Array(ab);
  let bin = '';
  bytes.forEach(b => { bin += String.fromCharCode(b); });
  const b64 = btoa(bin);
  if (b64.length > 500 * 1024) throw new Error('Audio too large');
  const res = await fetch('/api/voice/transcribe', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ audio_b64: b64, mime_type: blob.type || 'audio/webm' }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

async function speakApi(text: string): Promise<{ audio_base64?: string; mime_type?: string; brief_text?: string }> {
  const res = await fetch('/api/voice/speak', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ brief_text: text }),
  });
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

function playSynthesis(text: string, onEnd: () => void): SpeechSynthesisUtterance | null {
  if (!window.speechSynthesis) { onEnd(); return null; }
  const utt = new SpeechSynthesisUtterance(text);
  utt.rate = 1.1;
  utt.onend = onEnd;
  utt.onerror = onEnd;
  window.speechSynthesis.speak(utt);
  return utt;
}

export function VoiceModeBar({
  onTranscript,
  disabled = false,
  pendingBriefText,
  onBriefSpoken,
}: VoiceModeBarProps) {
  const [state, setState] = useState<VoiceState>('idle');
  const [error, setError] = useState<string | null>(null);
  const [levels, setLevels] = useState<number[]>(Array(12).fill(0));

  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const audioCtxRef = useRef<AudioContext | null>(null);
  const analyserRef = useRef<AnalyserNode | null>(null);
  const animFrameRef = useRef<number>(0);
  const silenceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const maxTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const audioElRef = useRef<HTMLAudioElement | null>(null);
  const synthRef = useRef<SpeechSynthesisUtterance | null>(null);

  // ---------------------------------------------------------------------------
  // Waveform animation
  // ---------------------------------------------------------------------------
  const startWaveform = useCallback((stream: MediaStream) => {
    const ctx = new AudioContext();
    const src = ctx.createMediaStreamSource(stream);
    const analyser = ctx.createAnalyser();
    analyser.fftSize = 64;
    src.connect(analyser);
    audioCtxRef.current = ctx;
    analyserRef.current = analyser;

    const data = new Uint8Array(analyser.frequencyBinCount);
    let silenceMs = 0;
    let lastTs = performance.now();

    const tick = () => {
      analyser.getByteFrequencyData(data);
      const bars = Array.from({ length: 12 }, (_, i) => {
        const idx = Math.floor((i / 12) * data.length);
        return Math.round((data[idx] / 255) * 100);
      });
      setLevels(bars);

      // Silence detection
      const rms = Math.sqrt(data.reduce((s, v) => s + v * v, 0) / data.length);
      const now = performance.now();
      const delta = now - lastTs;
      lastTs = now;
      if (rms < SILENCE_THRESHOLD) {
        silenceMs += delta;
        if (silenceMs >= SILENCE_DURATION_MS && recorderRef.current?.state === 'recording') {
          stopRecording();
          return;
        }
      } else {
        silenceMs = 0;
      }
      animFrameRef.current = requestAnimationFrame(tick);
    };
    animFrameRef.current = requestAnimationFrame(tick);
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const stopWaveform = useCallback(() => {
    cancelAnimationFrame(animFrameRef.current);
    audioCtxRef.current?.close().catch(() => {});
    audioCtxRef.current = null;
    analyserRef.current = null;
    setLevels(Array(12).fill(0));
  }, []);

  // ---------------------------------------------------------------------------
  // TTS barge-in cancel
  // ---------------------------------------------------------------------------
  const cancelTTS = useCallback(() => {
    if (audioElRef.current) {
      audioElRef.current.pause();
      audioElRef.current.src = '';
      audioElRef.current = null;
    }
    if (synthRef.current) {
      window.speechSynthesis?.cancel();
      synthRef.current = null;
    }
  }, []);

  // ---------------------------------------------------------------------------
  // Auto-speak when pendingBriefText changes
  // ---------------------------------------------------------------------------
  useEffect(() => {
    if (!pendingBriefText || state !== 'idle') return;
    setState('speaking');
    (async () => {
      try {
        const data = await speakApi(pendingBriefText);
        if (data.audio_base64) {
          const audio = new Audio(`data:${data.mime_type ?? 'audio/wav'};base64,${data.audio_base64}`);
          audioElRef.current = audio;
          audio.onended = () => { setState('idle'); onBriefSpoken?.(); };
          audio.onerror = () => { setState('idle'); onBriefSpoken?.(); };
          audio.play().catch(() => { setState('idle'); onBriefSpoken?.(); });
        } else {
          const text = data.brief_text || pendingBriefText;
          synthRef.current = playSynthesis(text, () => { setState('idle'); onBriefSpoken?.(); });
          if (!synthRef.current) { setState('idle'); onBriefSpoken?.(); }
        }
      } catch {
        setState('idle');
        onBriefSpoken?.();
      }
    })();
  }, [pendingBriefText]); // eslint-disable-line react-hooks/exhaustive-deps

  // ---------------------------------------------------------------------------
  // Recording
  // ---------------------------------------------------------------------------
  const stopRecording = useCallback(() => {
    if (silenceTimerRef.current) { clearTimeout(silenceTimerRef.current); }
    if (maxTimerRef.current) { clearTimeout(maxTimerRef.current); }
    stopWaveform();
    if (recorderRef.current?.state === 'recording') {
      recorderRef.current.stop();
    }
  }, [stopWaveform]);

  const handleStop = useCallback(async (chunks: Blob[], mimeType: string) => {
    setState('processing');
    try {
      const blob = new Blob(chunks, { type: mimeType });
      const { text, pii_masked_count } = await transcribeApi(blob);
      if (text.trim()) onTranscript(text.trim(), pii_masked_count ?? 0);
      setState('idle');
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Transcription failed');
      setState('error');
    }
  }, [onTranscript]);

  const startRecording = useCallback(async () => {
    setError(null);
    // Barge-in: cancel any active TTS
    cancelTTS();
    if (state === 'speaking') setState('idle');

    if (!window.MediaRecorder) {
      // Web Speech API fallback
      const SR = window.SpeechRecognition ?? (window as any).webkitSpeechRecognition;
      if (!SR) { setError('Voice not supported'); setState('error'); return; }
      const rec = new SR();
      rec.lang = 'en-US';
      setState('recording');
      rec.onresult = async (e: any) => {
        const txt: string = e.results[0]?.[0]?.transcript ?? '';
        if (txt.trim()) {
          setState('processing');
          try {
            const res = await fetch('/api/voice/transcribe', {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({ audio_b64: '', passthrough_text: txt }),
            });
            const d = res.ok ? await res.json() : { text: txt, pii_masked_count: 0 };
            onTranscript(d.text || txt, d.pii_masked_count ?? 0);
          } catch { onTranscript(txt, 0); }
        }
        setState('idle');
      };
      rec.onerror = () => setState('idle');
      rec.start();
      return;
    }

    let stream: MediaStream;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); }
    catch { setError('Mic access denied'); setState('error'); return; }

    const mime = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus' : 'audio/webm';
    const recorder = new MediaRecorder(stream, { mimeType: mime });
    chunksRef.current = [];
    recorder.ondataavailable = e => { if (e.data.size > 0) chunksRef.current.push(e.data); };
    recorder.onstop = () => {
      stream.getTracks().forEach(t => t.stop());
      handleStop(chunksRef.current, mime);
    };
    recorder.start();
    recorderRef.current = recorder;
    setState('recording');
    startWaveform(stream);
    maxTimerRef.current = setTimeout(stopRecording, MAX_RECORD_MS);
  }, [state, cancelTTS, startWaveform, stopRecording, handleStop, onTranscript]);

  useEffect(() => () => {
    stopRecording();
    cancelTTS();
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  const handleMicClick = () => {
    if (disabled) return;
    if (state === 'recording') stopRecording();
    else if (state === 'speaking') { cancelTTS(); setState('idle'); }
    else if (state === 'idle' || state === 'error') startRecording();
  };

  const isRec = state === 'recording';
  const isSpeaking = state === 'speaking';
  const isProcessing = state === 'processing';

  return (
    <div className="flex items-center gap-3 px-3 py-2 rounded-xl bg-slate-900/80 border border-slate-800">
      {/* Waveform bars */}
      <div className="flex items-end gap-0.5 h-6 w-20" aria-hidden>
        {levels.map((h, i) => (
          <div
            key={i}
            className={`flex-1 rounded-sm transition-all duration-75 ${isRec ? 'bg-teal-400' : 'bg-slate-700'}`}
            style={{ height: `${Math.max(isRec ? h : 0, 4)}%` }}
          />
        ))}
      </div>

      {/* Mic button */}
      <button
        type="button"
        onClick={handleMicClick}
        disabled={disabled || isProcessing}
        aria-label={isRec ? 'Stop recording' : isSpeaking ? 'Stop speaking' : 'Start voice input'}
        aria-pressed={isRec}
        className={[
          'relative flex items-center justify-center rounded-full w-9 h-9 border-2',
          'transition-all duration-200 focus:outline-none focus:ring-2 focus:ring-offset-1',
          disabled || isProcessing
            ? 'opacity-40 cursor-not-allowed border-slate-700 bg-slate-800'
            : isRec
            ? 'border-red-500 bg-red-500/20 shadow-[0_0_10px_rgba(239,68,68,0.5)] cursor-pointer'
            : isSpeaking
            ? 'border-sky-500 bg-sky-500/20 cursor-pointer'
            : 'border-indigo-500 bg-slate-800 cursor-pointer hover:bg-slate-700',
        ].join(' ')}
      >
        {isProcessing ? (
          <Loader2 className="w-4 h-4 text-indigo-400 animate-spin" />
        ) : isRec ? (
          <>
            <span className="absolute inset-0 rounded-full border-2 border-red-500 animate-ping opacity-50" />
            <MicOff className="w-4 h-4 text-red-400 relative z-10" />
          </>
        ) : isSpeaking ? (
          <VolumeX className="w-4 h-4 text-sky-400" />
        ) : (
          <Mic className="w-4 h-4 text-indigo-400" />
        )}
      </button>

      {/* Speaking indicator */}
      {isSpeaking && (
        <div className="flex items-center gap-1.5 text-xs text-sky-400">
          <Volume2 className="w-3.5 h-3.5 animate-pulse" />
          <span>Speaking…</span>
        </div>
      )}

      {/* Status label */}
      {!isSpeaking && (
        <span className={`text-[10px] font-medium ${isRec ? 'text-red-400' : isProcessing ? 'text-indigo-400' : 'text-slate-500'}`}>
          {isRec ? 'recording — silence auto-stops' : isProcessing ? 'transcribing…' : 'voice ready'}
        </span>
      )}

      {/* Error */}
      {state === 'error' && error && (
        <span className="text-[10px] text-rose-400 max-w-[160px] truncate">{error}</span>
      )}
    </div>
  );
}
