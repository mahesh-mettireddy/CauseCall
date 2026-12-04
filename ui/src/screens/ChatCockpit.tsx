/**
 * ChatCockpit.tsx
 *
 * Chat-first conversational command interface for TriagePilot PRO.
 *
 * Layout:
 *   ┌─────────────────────────────────────────────────────────┐
 *   │  Conversation thread (scrollable)                       │
 *   ├─────────────────────────────────────────────────────────┤
 *   │  Live-data quick pills + file attach chips              │
 *   │  Composer bar: textarea + VoiceModeBar + Send           │
 *   └─────────────────────────────────────────────────────────┘
 */

import React, {
  useCallback, useEffect, useRef, useState,
} from 'react';
import {
  Send, Paperclip, X, Github, Shield, Globe,
  Clock, TrendingUp, DollarSign, ChevronDown,
  CheckCircle2, AlertTriangle, Info, Copy, Check,
} from 'lucide-react';
import { VoiceModeBar } from '../components/VoiceModeBar';

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------
interface Attachment {
  id: string;
  filename: string;
  content_b64: string;
  mime_type: string;
  pii_masked_count?: number;
}

interface LivePull {
  kind: 'github' | 'osv' | 'url';
  label: string;
  params: Record<string, string>;
}

interface PipelineStep {
  id: string;
  label: string;
  done: boolean;
  detail?: string;
}

interface VerdictData {
  severity?: string;
  trust_score?: number;
  sla_risk?: string;
  executive_summary?: string;
  citations?: string[];
  roi?: Record<string, unknown>;
  tts?: { brief_text?: string };
}

interface Message {
  id: string;
  role: 'user' | 'assistant';
  text: string;
  attachmentNames?: string[];
  livePullLabels?: string[];
  pipeline?: PipelineStep[];
  verdict?: VerdictData;
  pendingBrief?: string;
  ts: Date;
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function slaColor(risk: string | undefined) {
  if (risk === 'LOW') return 'text-emerald-400 bg-emerald-950/60 border-emerald-500/30';
  if (risk === 'MEDIUM') return 'text-amber-400 bg-amber-950/60 border-amber-500/30';
  return 'text-rose-400 bg-rose-950/60 border-rose-500/30';
}

function sevColor(sev: string | undefined) {
  if (sev === 'P1') return 'text-rose-400 bg-rose-950/60 border-rose-500/30';
  if (sev === 'P2') return 'text-amber-400 bg-amber-950/60 border-amber-500/30';
  if (sev === 'P3') return 'text-sky-400 bg-sky-950/60 border-sky-500/30';
  return 'text-slate-400 bg-slate-800/60 border-slate-700';
}

const STEP_SEQUENCE = [
  { id: 'pii_scrubbed',         label: '🛡️ Presidio PII' },
  { id: 'attachments_ingested', label: '📎 Files' },
  { id: 'live_data_pulled',     label: '🌐 Live Data' },
  { id: 'swarm_progress',       label: '⚡ Swarm' },
  { id: 'verdict_ready',        label: '✅ Verdict' },
];

// ---------------------------------------------------------------------------
// Component
// ---------------------------------------------------------------------------
export const ChatCockpit: React.FC = () => {
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState('');
  const [attachments, setAttachments] = useState<Attachment[]>([]);
  const [livePulls, setLivePulls] = useState<LivePull[]>([]);
  const [voiceMode, setVoiceMode] = useState(false);
  const [isStreaming, setIsStreaming] = useState(false);
  const [pendingBrief, setPendingBrief] = useState<string | undefined>(undefined);
  const [urlPrompt, setUrlPrompt] = useState(false);
  const [urlInput, setUrlInput] = useState('');

  const threadRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);
  const textareaRef = useRef<HTMLTextAreaElement>(null);

  // Scroll to bottom on new messages
  useEffect(() => {
    threadRef.current?.scrollTo({ top: threadRef.current.scrollHeight, behavior: 'smooth' });
  }, [messages]);

  // ---------------------------------------------------------------------------
  // File attachment
  // ---------------------------------------------------------------------------
  const handleFileSelect = useCallback(async (files: FileList | null) => {
    if (!files) return;
    for (const file of Array.from(files)) {
      if (file.size > 2 * 1024 * 1024) {
        alert(`${file.name} exceeds 2 MB limit`);
        continue;
      }
      const ab = await file.arrayBuffer();
      const bytes = new Uint8Array(ab);
      let bin = '';
      bytes.forEach(b => { bin += String.fromCharCode(b); });
      const b64 = btoa(bin);
      setAttachments(prev => [
        ...prev,
        { id: crypto.randomUUID(), filename: file.name, content_b64: b64, mime_type: file.type },
      ]);
    }
  }, []);

  // ---------------------------------------------------------------------------
  // Live-pull pills
  // ---------------------------------------------------------------------------
  const addGitHubPull = () => {
    const repo = window.prompt('GitHub owner/repo (e.g. fastapi/fastapi):');
    if (!repo?.trim()) return;
    setLivePulls(p => [...p, { kind: 'github', label: `GitHub: ${repo}`, params: { owner_repo: repo.trim() } }]);
  };
  const addOsvPull = () => {
    const pkg = window.prompt('PyPI package name (e.g. requests):');
    if (!pkg?.trim()) return;
    setLivePulls(p => [...p, { kind: 'osv', label: `OSV CVEs: ${pkg}`, params: { package: pkg.trim(), ecosystem: 'PyPI' } }]);
  };
  const addUrlPull = (url: string) => {
    if (!url.startsWith('https://')) { alert('Only HTTPS URLs permitted'); return; }
    setLivePulls(p => [...p, { kind: 'url', label: `URL: ${url.slice(8, 40)}…`, params: { url } }]);
  };

  // ---------------------------------------------------------------------------
  // Send
  // ---------------------------------------------------------------------------
  const handleSend = useCallback(async () => {
    const text = input.trim();
    if (!text || isStreaming) return;

    const userMsg: Message = {
      id: crypto.randomUUID(),
      role: 'user',
      text,
      attachmentNames: attachments.map(a => a.filename),
      livePullLabels: livePulls.map(p => p.label),
      ts: new Date(),
    };
    const assistantMsgId = crypto.randomUUID();
    const assistantMsg: Message = {
      id: assistantMsgId,
      role: 'assistant',
      text: '',
      pipeline: STEP_SEQUENCE.map(s => ({ ...s, done: false })),
      ts: new Date(),
    };
    setMessages(prev => [...prev, userMsg, assistantMsg]);
    setInput('');
    const capturedAttachments = [...attachments];
    const capturedPulls = [...livePulls];
    setAttachments([]);
    setLivePulls([]);
    setIsStreaming(true);

    try {
      const res = await fetch('/api/chat/stream', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          message: text,
          session_id: 'cockpit',
          attachments: capturedAttachments,
          live_pulls: capturedPulls,
          voice_mode: voiceMode,
        }),
      });
      if (!res.ok || !res.body) throw new Error(`HTTP ${res.status}`);

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const parts = buf.split('\n\n');
        buf = parts.pop() ?? '';
        for (const part of parts) {
          const dataLine = part.split('\n').find(l => l.startsWith('data:'));
          if (!dataLine) continue;
          try {
            const eventLine = part.split('\n').find(l => l.startsWith('event:'));
            const eventType = eventLine?.slice(6).trim() ?? 'message';
            const data = JSON.parse(dataLine.slice(5).trim());

            setMessages(prev => prev.map(m => {
              if (m.id !== assistantMsgId) return m;
              const updatedPipeline = m.pipeline?.map(step =>
                step.id === eventType
                  ? { ...step, done: true, detail: data.latency_ms ? `${data.latency_ms}ms` : undefined }
                  : step
              );
              if (eventType === 'verdict_ready') {
                const brief = data.tts?.brief_text || data.spoken_brief || data.executive_summary || '';
                return {
                  ...m,
                  pipeline: updatedPipeline,
                  verdict: data,
                  text: data.executive_summary || '',
                  pendingBrief: voiceMode ? brief : undefined,
                };
              }
              return { ...m, pipeline: updatedPipeline };
            }));

            if (eventType === 'verdict_ready' && voiceMode) {
              const brief = data.tts?.brief_text || data.spoken_brief || data.executive_summary || '';
              if (brief) setPendingBrief(brief);
            }
          } catch { /* skip malformed events */ }
        }
      }
    } catch (err) {
      setMessages(prev => prev.map(m =>
        m.id === assistantMsgId
          ? { ...m, text: `Error: ${err instanceof Error ? err.message : 'Request failed'}` }
          : m
      ));
    } finally {
      setIsStreaming(false);
    }
  }, [input, isStreaming, attachments, livePulls, voiceMode]);

  const handleKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); handleSend(); }
  };

  // ---------------------------------------------------------------------------
  // Render helpers
  // ---------------------------------------------------------------------------
  const CopyButton: React.FC<{ text: string }> = ({ text }) => {
    const [copied, setCopied] = useState(false);
    const copy = () => {
      navigator.clipboard.writeText(text).then(() => {
        setCopied(true);
        setTimeout(() => setCopied(false), 2000);
      });
    };
    return (
      <button
        onClick={copy}
        aria-label={copied ? 'Copied!' : 'Copy executive brief'}
        className="flex items-center gap-1 px-2 py-0.5 rounded text-[10px] font-medium text-slate-400 hover:text-slate-200 border border-slate-700 hover:border-slate-600 transition-colors"
      >
        {copied ? <Check className="w-3 h-3 text-emerald-400" /> : <Copy className="w-3 h-3" />}
        <span aria-live="polite">{copied ? 'Copied!' : 'Copy brief'}</span>
      </button>
    );
  };

  return (
    <div className="flex flex-col h-[calc(100vh-9rem)] max-w-4xl mx-auto">
      {/* Thread */}
      <div
        ref={threadRef}
        className="flex-1 overflow-y-auto space-y-4 py-4 px-2 scroll-smooth"
        aria-label="Conversation"
        role="log"
        aria-live="polite"
      >
        {messages.length === 0 && (
          <div className="flex flex-col items-center justify-center h-full gap-3 text-slate-500">
            <div className="p-4 rounded-2xl bg-slate-900/60 border border-slate-800">
              <Shield className="w-10 h-10 text-teal-500/60" />
            </div>
            <p className="text-sm font-medium text-slate-400">Ask anything about your incident</p>
            <p className="text-xs text-slate-600 max-w-xs text-center">
              Attach logs, CSVs, or PDFs. Pull live GitHub issues or CVEs. Use voice mode for hands-free ops.
            </p>
          </div>
        )}

        {messages.map(msg => (
          <div
            key={msg.id}
            className={`flex ${msg.role === 'user' ? 'justify-end' : 'justify-start'}`}
          >
            {msg.role === 'user' ? (
              <div className="max-w-[75%] rounded-2xl rounded-tr-sm bg-teal-700/40 border border-teal-600/30 px-4 py-2.5">
                <p className="text-sm text-slate-100 whitespace-pre-wrap">{msg.text}</p>
                {msg.attachmentNames && msg.attachmentNames.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-1.5">
                    {msg.attachmentNames.map(n => (
                      <span key={n} className="text-[10px] px-1.5 py-0.5 rounded bg-teal-900/60 text-teal-300 border border-teal-500/30">
                        📎 {n}
                      </span>
                    ))}
                  </div>
                )}
                {msg.livePullLabels && msg.livePullLabels.length > 0 && (
                  <div className="flex flex-wrap gap-1 mt-1">
                    {msg.livePullLabels.map(l => (
                      <span key={l} className="text-[10px] px-1.5 py-0.5 rounded bg-sky-900/60 text-sky-300 border border-sky-500/30">
                        🌐 {l}
                      </span>
                    ))}
                  </div>
                )}
                <p className="text-[9px] text-slate-500 mt-1 text-right">{msg.ts.toLocaleTimeString()}</p>
              </div>
            ) : (
              <div className="max-w-[80%] w-full rounded-2xl rounded-tl-sm bg-slate-900/80 border border-slate-800 overflow-hidden">
                {/* Pipeline trace strip */}
                {msg.pipeline && (
                  <div className="flex items-center gap-1 px-3 py-2 border-b border-slate-800 bg-slate-950/40 overflow-x-auto">
                    {msg.pipeline.map((step, i) => (
                      <React.Fragment key={step.id}>
                        <span className={`text-[10px] font-mono px-1.5 py-0.5 rounded whitespace-nowrap transition-colors ${
                          step.done
                            ? 'text-teal-300 bg-teal-950/80 border border-teal-500/30'
                            : 'text-slate-500 bg-slate-800/60 border border-slate-700'
                        }`}>
                          {step.label}{step.detail ? ` (${step.detail})` : ''}
                        </span>
                        {i < msg.pipeline!.length - 1 && (
                          <span className="text-slate-700 text-[10px]">›</span>
                        )}
                      </React.Fragment>
                    ))}
                  </div>
                )}

                {/* Verdict card */}
                {msg.verdict && (
                  <div className="px-4 py-3 space-y-2.5">
                    {/* Severity / Trust / SLA row */}
                    <div className="flex flex-wrap items-center gap-2">
                      <span className={`text-[10px] font-bold px-2 py-0.5 rounded border ${sevColor(msg.verdict.severity)}`}>
                        {msg.verdict.severity ?? 'P3'}
                      </span>
                      <span className="text-[10px] font-mono text-slate-300 bg-slate-800/60 px-2 py-0.5 rounded border border-slate-700">
                        Trust {((msg.verdict.trust_score ?? 0) * 100).toFixed(0)}%
                      </span>
                      <span className={`text-[10px] font-bold px-2 py-0.5 rounded border ${slaColor(msg.verdict.sla_risk)}`}>
                        SLA {msg.verdict.sla_risk ?? 'MEDIUM'}
                      </span>
                      {msg.verdict.roi && (
                        <span className="text-[10px] font-mono text-sky-300 bg-sky-950/50 px-2 py-0.5 rounded border border-sky-500/30">
                          ~{String(msg.verdict.roi['time_saved_min'] ?? 0)} min saved
                        </span>
                      )}
                    </div>

                    {/* Summary */}
                    <p className="text-sm text-slate-100 leading-relaxed">
                      {msg.verdict.executive_summary || msg.text}
                    </p>

                    {/* Citations */}
                    {msg.verdict.citations && msg.verdict.citations.length > 0 && (
                      <div className="space-y-1">
                        <p className="text-[10px] uppercase font-bold text-slate-500">Grounded Sources</p>
                        {msg.verdict.citations.map((c, i) => (
                          <p key={i} className="text-[11px] font-mono text-sky-400 bg-sky-950/30 px-2 py-1 rounded border border-sky-500/20">
                            {typeof c === 'string' ? c : JSON.stringify(c)}
                          </p>
                        ))}
                      </div>
                    )}

                    <CopyButton text={msg.verdict.executive_summary || msg.text} />
                  </div>
                )}

                {/* Streaming placeholder */}
                {!msg.verdict && (
                  <div className="px-4 py-3">
                    {msg.text ? (
                      <p className="text-sm text-slate-300 whitespace-pre-wrap">{msg.text}</p>
                    ) : (
                      <div className="flex items-center gap-2 text-slate-500 text-sm">
                        <span className="w-1.5 h-1.5 rounded-full bg-teal-400 animate-pulse" />
                        <span>Analysing…</span>
                      </div>
                    )}
                  </div>
                )}

                <p className="text-[9px] text-slate-600 px-4 pb-2">{msg.ts.toLocaleTimeString()}</p>
              </div>
            )}
          </div>
        ))}
      </div>

      {/* Composer area */}
      <div className="border-t border-slate-800 bg-slate-950/80 backdrop-blur-sm pt-3 pb-4 px-2 space-y-2">
        {/* Quick pills */}
        <div className="flex flex-wrap items-center gap-2">
          <button
            onClick={addGitHubPull}
            className="flex items-center gap-1 text-[10px] font-semibold px-2.5 py-1 rounded-full bg-slate-800 border border-slate-700 text-slate-300 hover:border-sky-500/50 hover:text-sky-300 transition-colors"
          >
            <Github className="w-3 h-3" /> Pull GitHub Issues
          </button>
          <button
            onClick={addOsvPull}
            className="flex items-center gap-1 text-[10px] font-semibold px-2.5 py-1 rounded-full bg-slate-800 border border-slate-700 text-slate-300 hover:border-amber-500/50 hover:text-amber-300 transition-colors"
          >
            <Shield className="w-3 h-3" /> Pull OSV CVEs
          </button>
          <button
            onClick={() => setUrlPrompt(v => !v)}
            className="flex items-center gap-1 text-[10px] font-semibold px-2.5 py-1 rounded-full bg-slate-800 border border-slate-700 text-slate-300 hover:border-teal-500/50 hover:text-teal-300 transition-colors"
          >
            <Globe className="w-3 h-3" /> Pull Live URL
          </button>
          <button
            onClick={() => setVoiceMode(v => !v)}
            className={`flex items-center gap-1 text-[10px] font-semibold px-2.5 py-1 rounded-full border transition-colors ${
              voiceMode
                ? 'bg-indigo-950 border-indigo-500/50 text-indigo-300'
                : 'bg-slate-800 border-slate-700 text-slate-300 hover:border-indigo-500/50'
            }`}
            aria-pressed={voiceMode}
          >
            🎙️ Voice Mode {voiceMode ? 'ON' : 'OFF'}
          </button>
        </div>

        {/* URL input (shown when prompt active) */}
        {urlPrompt && (
          <div className="flex gap-2">
            <input
              value={urlInput}
              onChange={e => setUrlInput(e.target.value)}
              placeholder="https://status.example.com (SSRF-validated)"
              className="flex-1 bg-slate-800 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-100 focus:outline-none focus:border-teal-500"
              onKeyDown={e => { if (e.key === 'Enter') { addUrlPull(urlInput); setUrlInput(''); setUrlPrompt(false); } }}
            />
            <button
              onClick={() => { addUrlPull(urlInput); setUrlInput(''); setUrlPrompt(false); }}
              className="px-3 py-1.5 rounded-lg bg-teal-700 text-white text-xs font-semibold"
            >Add</button>
          </div>
        )}

        {/* Active pull/file chips */}
        {(attachments.length > 0 || livePulls.length > 0) && (
          <div className="flex flex-wrap gap-1.5">
            {attachments.map(a => (
              <span key={a.id} className="flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-teal-950/80 text-teal-300 border border-teal-500/30">
                📎 {a.filename}
                <button onClick={() => setAttachments(p => p.filter(x => x.id !== a.id))} aria-label="Remove attachment">
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            ))}
            {livePulls.map((p, i) => (
              <span key={i} className="flex items-center gap-1 text-[10px] px-2 py-0.5 rounded-full bg-sky-950/80 text-sky-300 border border-sky-500/30">
                🌐 {p.label}
                <button onClick={() => setLivePulls(prev => prev.filter((_, j) => j !== i))} aria-label="Remove pull">
                  <X className="w-2.5 h-2.5" />
                </button>
              </span>
            ))}
          </div>
        )}

        {/* Voice mode bar */}
        {voiceMode && (
          <VoiceModeBar
            onTranscript={(text, count) => setInput(prev => prev ? `${prev}\n${text}` : text)}
            disabled={isStreaming}
            pendingBriefText={pendingBrief}
            onBriefSpoken={() => setPendingBrief(undefined)}
          />
        )}

        {/* Text composer */}
        <div className="flex gap-2 items-end">
          {/* File attach */}
          <button
            onClick={() => fileRef.current?.click()}
            aria-label="Attach file"
            disabled={isStreaming}
            className="flex-shrink-0 p-2 rounded-lg bg-slate-800 border border-slate-700 text-slate-400 hover:text-slate-200 hover:border-slate-600 transition-colors disabled:opacity-40"
          >
            <Paperclip className="w-4 h-4" />
          </button>
          <input
            ref={fileRef}
            type="file"
            multiple
            accept=".pdf,.md,.txt,.log,.json,.csv"
            className="hidden"
            onChange={e => handleFileSelect(e.target.files)}
          />

          <textarea
            ref={textareaRef}
            value={input}
            onChange={e => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Describe the incident, paste logs, or use voice… (Shift+Enter for new line)"
            rows={2}
            className="flex-1 resize-none bg-slate-900 border border-slate-800 rounded-xl px-3 py-2.5 text-sm text-slate-100 focus:outline-none focus:border-teal-500 leading-relaxed"
            aria-label="Message input"
            disabled={isStreaming}
          />

          <button
            onClick={handleSend}
            disabled={!input.trim() || isStreaming}
            aria-label="Send message"
            className="flex-shrink-0 p-2.5 rounded-xl bg-teal-600 hover:bg-teal-500 text-white transition-colors disabled:opacity-40 disabled:cursor-not-allowed shadow-lg shadow-teal-900/40"
          >
            <Send className="w-4 h-4" />
          </button>
        </div>
      </div>
    </div>
  );
};
