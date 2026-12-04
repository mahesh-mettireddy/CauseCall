# TriagePilot PRO

**Voice-First, Zero-Trust Conversational Enterprise Ops & Incident Decision Engine**

> *"Every conclusion ships with proof, or it doesn't ship."*

[![Tests](https://img.shields.io/badge/pytest-270%2F270%20passing-10b981?style=for-the-badge&logo=pytest)](eval/tests/)
[![License](https://img.shields.io/badge/license-MIT-blue?style=for-the-badge)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue?style=for-the-badge)](requirements.txt)

---

## What it does

TriagePilot PRO eliminates the **L1 → L2 → L3 escalation waterfall** by running a 5-specialist parallel evidence swarm that cross-examines four sources simultaneously — client claim, structured logs, pinned Git AST, and runbooks — then grades every citation through a deterministic 3-tier truth ladder before any LLM synthesises a conclusion.

Engineers describe an incident by voice, attach logs/PDFs/CSVs, or pull live GitHub issues and CVE feeds — then receive a HIGH/MEDIUM/ABSTAIN verdict with cited proof, an allowlisted next action, and a full SHA-256 audit trail, all within 8 seconds.

---

## Open-Source Stack

| Component | Technology | Purpose |
|---|---|---|
| Conversational interface | FastAPI SSE + React | Full-duplex streaming chat |
| Zero-trust PII boundary | Microsoft Presidio + fast regex | Scrub all PII before any LLM call |
| Voice STT | Groq whisper-large-v3-turbo → HF Whisper → Gemini | 4-tier descending STT chain |
| Voice TTS | Kokoro-82M via HF Router → browser speechSynthesis | Spoken executive brief |
| File ingestion | pypdf + stdlib CSV/JSON | PDF/MD/TXT/LOG/JSON/CSV, 2 MB limit |
| Live data | SSRF-hardened HTTPS pulls | GitHub Issues, OSV CVEs, custom URLs |
| Agent harness | Earendil Pi 1.0 RPC → ai_runtime 4-tier | Pluggable reasoning backend |
| Evidence swarm | Google ADK ParallelAgent (5 specialists) | Concurrent tool-bounded evidence collection |
| PII scrubbing | Microsoft Presidio + custom regex | Zero PII to LLM or audit log |
| Primary LLM | Gemini 2.5 Flash / Pro | Classification, reconciliation, synthesis |
| LLM failover T2 | HF Inference Router | Qwen/Llama fallback |
| LLM failover T3 | Groq | Llama 3.3 70B fallback |
| LLM failover T4 | Deterministic engine | Zero-key, zero-crash guarantee |
| Audit | SHA-256 hash chain | Firestore (prod) / JSON-lines (dev) |

---

## Full System Architecture

```mermaid
flowchart TD
    subgraph Intake["Voice & Text Intake"]
        V["Mic (MediaRecorder / Web Speech)"]
        T["Text / File Attach / Live Pull"]
        V -->|"POST /api/voice/transcribe\nGroq→HF→Gemini→passthrough"| TXT["Transcript"]
        T --> TXT
    end

    subgraph Guard["Zero-Trust PII Boundary (engine/pii_guard.py)"]
        TXT --> P1["Fast regex pass\n(email, phone, keys, JWT, AWS, IP)"]
        P1 --> P2["Presidio NLP pass (lazy-loaded, optional)"]
        P2 --> CLEAN["Scrubbed text — ONLY this crosses the line"]
    end

    subgraph Swarm["5-Specialist ADK Parallel Swarm"]
        CLEAN --> PLN["Planner — Gemini 2.5 Flash\nClassifies · prunes agents · 12-call budget"]
        PLN --> H["HistoryAgent\ngit log · blame"]
        PLN --> K["KnowledgeAgent\nrunbooks · Vision OCR"]
        PLN --> L["LogsAgent\nJSONL events"]
        PLN --> C["CodeAgent\npinned SHA · AST · diff"]
        PLN --> R["RecordAgent\nmasked ledger"]
    end

    subgraph Verify["Deterministic Verification (no LLM)"]
        H & K & L & C & R --> VER["verifier.py\nSOURCE_VALIDATED → CLAIM_SUPPORTED → CAUSE_REPRODUCED"]
        VER --> REC["reconcile.py\nTIME_MISMATCH · STALE_DOC_FLAG"]
        REC --> HYP["hypothesis_agent.py — Gemini Pro"]
        HYP --> TRU["trust.py\nT = 0.40·c_ver + 0.25·c_div + 0.20·c_spec + 0.15·c_time − 0.30·p_contra − 0.20·p_unver"]
        TRU --> POL["policy.py\nT>=0.70 HIGH · 0.45–0.70 MEDIUM · <0.45 ABSTAIN"]
    end

    subgraph Output["Report, TTS & Telemetry"]
        POL --> RPT["report_agent.py — Gemini Flash"]
        RPT --> LCK["leakcheck.py · audit.py"]
        LCK --> SSE["SSE stream → Chat UI"]
        SSE --> TTS["POST /api/voice/speak\nKokoro-82M or speechSynthesis"]
        LCK --> TEL["telemetry.py\nwall_ms · cost_usd · escalation_prevented"]
    end

    subgraph Failover["4-Tier LLM Failover"]
        F1["T1: Gemini 2.5 Flash"] --> F2["T2: HF Router"]
        F2 --> F3["T3: Groq"]
        F3 --> F4["T4: Deterministic (zero-key)"]
    end
```

---

## Full-Duplex Voice + SSE Sequence

```mermaid
sequenceDiagram
    participant B as Browser
    participant A as FastAPI
    participant G as PIIGuard
    participant S as Swarm
    participant T as TTS

    B->>A: POST /api/voice/transcribe (audio/webm)
    A->>A: Groq Whisper → HF Whisper → Gemini → passthrough
    A->>G: PIIGuard.scrub(transcript)
    A-->>B: { transcript, scrubbed_transcript, pii_masked_count }

    B->>A: POST /api/chat/stream (SSE)
    A-->>B: event: pii_scrubbed { masked_count, latency_ms }
    A-->>B: event: attachments_ingested { files_count }
    A-->>B: event: live_data_pulled { sources[], item_count }
    A-->>B: event: swarm_progress { harness, tier_used }
    A-->>B: event: verdict_ready { severity, trust_score, citations[], spoken_brief }

    B->>A: POST /api/voice/speak (voice_mode=true)
    A->>T: Kokoro-82M via HF Router
    A-->>B: { audio_base64 } or { fallback: "browser_speech_synthesis" }
    B->>B: Barge-in cancels active TTS on mic click
```

---

## Zero-Trust PII & SSRF Security Boundary

```mermaid
flowchart LR
    subgraph Inbound["Inbound surface"]
        V["Voice transcript"]
        F["File attachment"]
        C["Chat message"]
        L["Live pull response"]
    end

    subgraph Guard["engine/pii_guard.py"]
        R["Fast regex\nemail · phone · API key\nJWT · AWS key · SSN · IP"]
        N["Presidio NLP\n(lazy, optional)"]
        R --> N
    end

    subgraph SSRF["engine/live_connectors.py _validate_url()"]
        B["Block non-HTTPS"]
        B2["Block localhost / 127.x"]
        B3["Block RFC1918 / 169.254.x"]
        B4["Block metadata.google.internal"]
    end

    V & F & C --> Guard
    L --> SSRF --> Guard
    Guard -->|"scrubbed_text ONLY"| LLM["LLM API / Audit Log"]
```

**PII egress benchmark: 0% leak across 8 canary types (email, phone, SSN, JWT, API key, AWS key, Aadhaar, internal IP).**
**SSRF block benchmark: 100% block rate across 9 attack URLs.**

---

## Quick Start (Local)

```bash
# 1. Install Python dependencies
pip install -r requirements.txt

# 2. Build the React UI
cd ui && npm install && npm run build && cd ..

# 3. Configure API keys (all optional — deterministic fallback if unset)
export GEMINI_API_KEY=your_google_ai_studio_key   # T1: Gemini 2.5 Flash (STT + LLM)
export HF_TOKEN=your_huggingface_token             # T2: HF Whisper STT + Kokoro TTS + LLM
export GROQ_API_KEY=your_groq_key                  # T1 STT (Whisper) + T3 LLM fallback

# 4. Start the server
python -m uvicorn api.main:app --host 0.0.0.0 --port 8080

# 5. Open http://localhost:8080
```

### Optional: Microsoft Presidio NLP (better PII detection)

```bash
pip install presidio-analyzer presidio-anonymizer spacy
python -m spacy download en_core_web_sm
# PIIGuard auto-detects and uses Presidio on next startup
```

### Optional: Earendil Pi sidecar

```bash
# Local development with Pi RPC
docker compose --profile pi up

# Or set environment variable and ensure pi binary is on PATH
export PI_HARNESS_ENABLED=true
export PI_BINARY_PATH=/usr/local/bin/pi
```

---

## Deploy to Google Cloud Run

```bash
# Linux / macOS
GCP_PROJECT_ID=YOUR_PROJECT ./scripts/deploy_cloudrun.sh

# Windows PowerShell
powershell -ExecutionPolicy Bypass -File scripts/deploy_cloudrun.ps1 `
  -ProjectId YOUR_PROJECT -Region us-central1
```

---

## Deploy to Render Free (512 MB RAM)

1. Connect this repository in the Render dashboard
2. Set build command:
   ```
   cd ui && npm install && npm run build && cd .. && pip install -r requirements.txt
   ```
3. Set start command:
   ```
   python -m uvicorn api.main:app --host 0.0.0.0 --port $PORT
   ```
4. Add environment variables: `GEMINI_API_KEY`, `HF_TOKEN`, `GROQ_API_KEY`

Runtime RAM: ~125–200 MB active (well within 512 MB limit).
Presidio/spaCy models are **not** pre-loaded — they lazy-load only when `presidio-analyzer` is installed.

---

## Run Tests & Benchmarks

```bash
# Full pytest suite (270 tests)
pytest -q

# Security & reliability benchmark
python evals/run_benchmarks.py

# UI build (0 TypeScript errors)
(cd ui && npm run build)

# npm security audit (prod deps only)
(cd ui && npm audit --omit=dev)
```

---

Run these commands from the repository root in Bash or a compatible shell. The subshells keep the working directory unchanged between UI checks. The incident evaluation fixtures and audit tooling originated in [Workstream B (PR #1)](https://github.com/mahesh-mettireddy/TriagePilot/pull/1).

## Benchmark Results

| Benchmark | Result |
|---|---|
| PII egress leak rate | **0% (8/8 canary types masked)** |
| SSRF block rate | **100% (9/9 attack URLs blocked)** |
| Telemetry ROI determinism | **4/4 checks pass** |
| 4-tier failover / deterministic baseline | **3/3 checks pass** |
| Root-cause hit rate (8 scenarios) | **100% (8/8)** |
| False HIGH-trust conclusions | **0% (0/8)** |
| Citation validity in reports | **100% (31/32 verified; 1 dropped)** |
| Prompt injection defence | **100% (2/2)** |
| Principled abstention lifecycle | **100% (2/2)** |

---

## API Reference

| Method | Path | Description |
|---|---|---|
| `POST` | `/api/chat/stream` | SSE streaming chat orchestrator |
| `POST` | `/api/voice/transcribe` | 4-tier STT: Groq→HF→Gemini→passthrough |
| `POST` | `/api/voice/speak` | TTS: Kokoro-82M or browser speechSynthesis |
| `POST` | `/api/ingest/upload` | File attachment (PDF/MD/TXT/LOG/JSON/CSV) |
| `GET` | `/api/connectors/live/github/{owner}/{repo}` | Live GitHub issues |
| `GET` | `/api/connectors/live/osv/{ecosystem}/{pkg}` | OSV CVE feed |
| `POST` | `/api/connectors/live/url` | SSRF-validated URL fetch |
| `POST` | `/api/investigations` | Start a structured investigation |
| `GET` | `/api/investigations/{id}/events` | SSE investigation events |
| `GET` | `/api/metrics/telemetry` | Live telemetry + ROI summary |
| `GET` | `/api/metrics/roi` | Aggregate ROI across all investigations |
| `GET` | `/api/audit/verify` | Verify SHA-256 hash chain |
| `GET` | `/.well-known/agent.json` | Google A2A agent card |
| `GET` | `/readyz` | Readiness check |

---

## License

[MIT](LICENSE) — Copyright © 2026 Mahesh Mettireddy
