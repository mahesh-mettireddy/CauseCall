/**
 * VoiceInputWidget.tsx
 *
 * Mic-button widget for TriagePilot PRO voice intake.
 *
 * Flow:
 *  1. User clicks the mic button → MediaRecorder captures audio (audio/webm).
 *  2. On stop, the blob is base64-encoded and POSTed to POST /api/voice/transcribe.
 *  3. Server calls Gemini 2.5 Flash multimodal; result is passed to onTranscript().
 *  4. If the browser has no MediaRecorder (or server fails) the widget falls back
 *     to the browser's Web Speech API (SpeechRecognition) and passes the result as
 *     plain text to the same POST /api/voice/transcribe endpoint with passthrough_text.
 *
 * Props:
 *  onTranscript(text: string) — called when a transcript is ready.
 *  disabled?                  — disables the button while an investigation runs.
 */

import React, { useCallback, useEffect, useRef, useState } from 'react';
import { Mic, MicOff, Loader2 } from 'lucide-react';

interface Props {
  onTranscript: (text: string) => void;
  disabled?: boolean;
}

type VoiceState = 'idle' | 'recording' | 'processing' | 'error';

// Web Speech API ambient declarations (not in every lib.dom.d.ts version)
declare global {
  interface Window {
    SpeechRecognition?: new () => SpeechRecognition;
    webkitSpeechRecognition?: new () => SpeechRecognition;
  }
  interface SpeechRecognition extends EventTarget {
    continuous: boolean;
    interimResults: boolean;
    lang: string;
    start(): void;
    stop(): void;
    onresult: ((event: SpeechRecognitionEvent) => void) | null;
    onerror: ((event: Event) => void) | null;
    onend: (() => void) | null;
  }
  interface SpeechRecognitionEvent extends Event {
    results: SpeechRecognitionResultList;
  }
  interface SpeechRecognitionResultList {
    readonly length: number;
    [index: number]: SpeechRecognitionResult;
  }
  interface SpeechRecognitionResult {
    readonly length: number;
    readonly isFinal: boolean;
    [index: number]: SpeechRecognitionAlternative;
  }
  interface SpeechRecognitionAlternative {
    readonly transcript: string;
    readonly confidence: number;
  }
}

const MAX_RECORD_MS = 30_000; // 30 s hard limit

async function transcribeViaApi(
  audioBlob: Blob | null,
  passthroughText?: string,
): Promise<string> {
  const body: Record<string, string> = {};
  if (passthroughText !== undefined) {
    body.passthrough_text = passthroughText;
    body.mime_type = 'text/plain';
    body.audio_b64 = '';
  } else if (audioBlob) {
    const arrayBuf = await audioBlob.arrayBuffer();
    const bytes = new Uint8Array(arrayBuf);
    let binary = '';
    bytes.forEach((b) => { binary += String.fromCharCode(b); });
    const b64 = btoa(binary);
    // Guard: 500 KB base64 limit
    if (b64.length > 500 * 1024) throw new Error('Audio recording too large (> 500 KB)');
    body.audio_b64 = b64;
    body.mime_type = audioBlob.type || 'audio/webm';
  } else {
    throw new Error('Nothing to transcribe');
  }

  const res = await fetch('/api/voice/transcribe', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    const detail = await res.json().catch(() => ({}));
    throw new Error((detail as any).detail ?? `HTTP ${res.status}`);
  }
  const data = (await res.json()) as { text: string; confidence: number; source: string };
  return data.text.trim();
}

export function VoiceInputWidget({ onTranscript, disabled = false }: Props) {
  const [voiceState, setVoiceState] = useState<VoiceState>('idle');
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const timeoutRef = useRef<ReturnType<typeof setTimeout> | null>(null);

  const clearTimeout_ = useCallback(() => {
    if (timeoutRef.current !== null) {
      clearTimeout(timeoutRef.current);
      timeoutRef.current = null;
    }
  }, []);

  // Cleanup on unmount
  useEffect(() => {
    return () => {
      clearTimeout_();
      if (mediaRecorderRef.current?.state === 'recording') {
        mediaRecorderRef.current.stop();
      }
    };
  }, [clearTimeout_]);

  const handleStop = useCallback(async (chunks: Blob[], mimeType: string) => {
    setVoiceState('processing');
    try {
      const blob = new Blob(chunks, { type: mimeType });
      const text = await transcribeViaApi(blob);
      if (text) onTranscript(text);
      setVoiceState('idle');
    } catch (err) {
      setErrorMsg(err instanceof Error ? err.message : 'Transcription failed');
      setVoiceState('error');
    }
  }, [onTranscript]);

  const startWebSpeech = useCallback(() => {
    const SpeechRec = window.SpeechRecognition ?? window.webkitSpeechRecognition;
    if (!SpeechRec) {
      setErrorMsg('Voice input not supported in this browser');
      setVoiceState('error');
      return;
    }
    const recognition = new SpeechRec();
    recognition.lang = 'en-US';
    recognition.interimResults = false;
    recognition.continuous = false;
    setVoiceState('recording');

    recognition.onresult = async (event: SpeechRecognitionEvent) => {
      const transcript = event.results[0]?.[0]?.transcript ?? '';
      if (transcript.trim()) {
        setVoiceState('processing');
        try {
          const text = await transcribeViaApi(null, transcript.trim());
          if (text) onTranscript(text);
        } catch {
          onTranscript(transcript.trim()); // raw fallback
        }
      }
      setVoiceState('idle');
    };
    recognition.onerror = () => {
      setErrorMsg('Speech recognition error');
      setVoiceState('error');
    };
    recognition.onend = () => {
      if (voiceState === 'recording') setVoiceState('idle');
    };
    recognition.start();
  }, [onTranscript, voiceState]);

  const startRecording = useCallback(async () => {
    setErrorMsg(null);
    // Try MediaRecorder first, fall back to Web Speech API
    if (!window.MediaRecorder) {
      startWebSpeech();
      return;
    }
    let stream: MediaStream;
    try {
      stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      startWebSpeech();
      return;
    }

    const mimeType = MediaRecorder.isTypeSupported('audio/webm;codecs=opus')
      ? 'audio/webm;codecs=opus'
      : 'audio/webm';

    const recorder = new MediaRecorder(stream, { mimeType });
    chunksRef.current = [];
    recorder.ondataavailable = (e) => { if (e.data.size > 0) chunksRef.current.push(e.data); };
    recorder.onstop = () => {
      stream.getTracks().forEach((t) => t.stop());
      handleStop(chunksRef.current, mimeType);
    };
    recorder.start();
    mediaRecorderRef.current = recorder;
    setVoiceState('recording');

    timeoutRef.current = setTimeout(() => stopRecording(), MAX_RECORD_MS);
  }, [handleStop, startWebSpeech]);

  const stopRecording = useCallback(() => {
    clearTimeout_();
    if (mediaRecorderRef.current?.state === 'recording') {
      mediaRecorderRef.current.stop();
      mediaRecorderRef.current = null;
    }
  }, [clearTimeout_]);

  const handleClick = () => {
    if (disabled) return;
    if (voiceState === 'recording') {
      stopRecording();
    } else if (voiceState === 'idle' || voiceState === 'error') {
      startRecording();
    }
  };

  const isActive = voiceState === 'recording';
  const isSpinning = voiceState === 'processing';

  return (
    <div className="flex flex-col items-center gap-1">
      <button
        type="button"
        onClick={handleClick}
        disabled={disabled || voiceState === 'processing'}
        title={
          voiceState === 'recording' ? 'Click to stop recording' :
          voiceState === 'processing' ? 'Transcribing…' :
          'Click to record voice input'
        }
        className={[
          'relative flex items-center justify-center rounded-full transition-all duration-200',
          'w-10 h-10 border-2 focus:outline-none focus:ring-2 focus:ring-offset-1',
          disabled || voiceState === 'processing'
            ? 'opacity-50 cursor-not-allowed border-slate-600 bg-slate-800'
            : isActive
            ? 'border-red-500 bg-red-500/20 shadow-[0_0_12px_rgba(239,68,68,0.6)] cursor-pointer hover:bg-red-500/30'
            : 'border-indigo-500 bg-slate-800 cursor-pointer hover:bg-slate-700 focus:ring-indigo-500',
        ].join(' ')}
        aria-label={isActive ? 'Stop recording' : 'Start voice input'}
        aria-pressed={isActive}
      >
        {isSpinning ? (
          <Loader2 className="w-5 h-5 text-indigo-400 animate-spin" />
        ) : isActive ? (
          <>
            {/* Pulsing ring animation while recording */}
            <span className="absolute inset-0 rounded-full border-2 border-red-500 animate-ping opacity-60" />
            <MicOff className="w-5 h-5 text-red-400 relative z-10" />
          </>
        ) : (
          <Mic className="w-5 h-5 text-indigo-400" />
        )}
      </button>

      {/* Status label */}
      <span className={[
        'text-xs font-medium leading-none',
        isActive ? 'text-red-400' : isSpinning ? 'text-indigo-400' : 'text-slate-500',
      ].join(' ')}>
        {isActive ? 'recording' : isSpinning ? 'transcribing' : 'voice'}
      </span>

      {/* Error */}
      {voiceState === 'error' && errorMsg && (
        <span className="text-xs text-red-400 max-w-[160px] text-center leading-tight">
          {errorMsg}
        </span>
      )}
    </div>
  );
}
