# TriagePilot PRO — Flagship Voice-Chat-OS Design Document

## Memory Budget (Render Free 512 MB)

| Component | Peak RAM | Notes |
|---|---|---|
| FastAPI + uvicorn | ~50 MB | Single worker |
| google-genai client | ~20 MB | Lazy-init on first call |
| spaCy en_core_web_sm | ~50 MB | Lazy-loaded only when PRESIDIO_ENABLED=true |
| In-memory caches (TTL 60 s) | ~5 MB | Live connector pull cache |
| Total headroom | **~125 MB active, ~200 MB peak** | Well within 512 MB limit |

**Rules:** Never import presidio/spaCy at module level. Lazy-load behind `PIIGuard._ensure_loaded()`. Never install `torch`, `transformers`, `pandas`, or `markitdown[all]`.

## Zero-Trust PII Boundary

```
Inbound text/audio/file
      │
      ▼
┌─────────────────────────────────────────────┐
│  PIIGuard.scrub()  (engine/pii_guard.py)    │
│  1. Fast regex pass (always, no deps)        │
│  2. Presidio NLP pass (if model loaded)      │
│  Returns: scrubbed_text, entity_counts       │
└──────────────────────┬──────────────────────┘
                       │  ONLY scrubbed_text crosses this line
                       ▼
              LLM API / Audit Log
```

**Contract:** Raw PII (emails, phones, keys, tokens, IPs) NEVER reaches any external API or audit log.

## SSRF Defence Rules

Block all outbound requests to:
- Non-HTTPS URLs
- `localhost`, `127.0.0.0/8`, `::1`
- RFC1918: `10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`
- Link-local: `169.254.0.0/16` (AWS/GCP metadata)
- Cloud metadata: `169.254.169.254`, `metadata.google.internal`

Enforced in `engine/live_connectors.py::_validate_url()` before every outbound HTTP call.

## SSE Streaming Contract

`POST /api/chat/stream` emits newline-delimited `data: <JSON>\n\n` events:

| Event type | Payload fields |
|---|---|
| `pii_scrubbed` | `masked_count`, `categories`, `latency_ms` |
| `attachments_ingested` | `files_count`, `chars_parsed` |
| `live_data_pulled` | `sources[]`, `item_count`, `latency_ms` |
| `swarm_progress` | `harness`, `tier_used`, `specialists_active` |
| `verdict_ready` | `severity`, `trust_score`, `sla_risk`, `roi`, `citations[]`, `executive_summary`, `spoken_brief` |
| `error` | `message` |

## Full-Duplex Voice Pipeline

```
Browser MediaRecorder (audio/webm)
  → POST /api/voice/transcribe
      → T1: Groq whisper-large-v3-turbo   (GROQ_API_KEY)
      → T2: HF whisper-large-v3-turbo     (HF_TOKEN)
      → T3: Gemini 2.5 Flash multimodal   (GEMINI_API_KEY)
      → T4: browser passthrough text      (zero-key fallback)
  → PIIGuard.scrub(transcript)
  → returns: { transcript, scrubbed_transcript, stt_provider, pii_masked_count }

POST /api/voice/speak
  → T1: Kokoro-82M via HF Router          (HF_TOKEN)
  → T2: browser speechSynthesis fallback  (zero-key)
  → returns: { audio_base64, mime_type, tts_provider }
     or:     { fallback: "browser_speech_synthesis", brief_text }
```

## Earendil Pi Adapter

`PI_HARNESS_ENABLED=true` + `pi` binary on PATH → routes reasoning calls through Pi RPC.
Fallback: existing `engine/ai_runtime.py` 4-tier chain.
Docker profile `--profile pi` documents the sidecar. Zero Node runtime required on Render Free.

## Component Map (new files)

| File | Role |
|---|---|
| `engine/pii_guard.py` | Zero-trust PII scrubber with Presidio + fast regex fallback |
| `engine/ingest.py` | File attachment ingestion (pdf/md/txt/log/json/csv), 2 MB limit |
| `engine/live_connectors.py` | SSRF-hardened GitHub/OSV/HTTP live pullers with TTL cache |
| `engine/pi_harness.py` | Earendil Pi RPC adapter with ai_runtime fallback |
| `api/ingest.py` | POST /api/ingest/upload |
| `api/connectors.py` | GET /api/connectors/live (GitHub, OSV, URL) |
| `api/chat.py` | POST /api/chat/stream — full SSE orchestrator |
| `ui/src/screens/ChatCockpit.tsx` | Chat-first conversational command interface |
| `ui/src/components/VoiceModeBar.tsx` | Full-duplex voice toggle with waveform + barge-in |
| `evals/run_benchmarks.py` | PII egress, SSRF block, telemetry, SSE end-to-end benchmarks |
