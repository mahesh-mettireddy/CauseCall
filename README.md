# CauseCall

> Every incident has a cause. Just ask.
>
> **Live Application:** https://causecall-staging-vwwtwgefpa-el.a.run.app

CauseCall is a voice-native incident response and governed remediation platform. Operating as an evidentiary bridge between live production telemetry, source repositories, operational runbooks, and engineering teams, CauseCall enables on-call engineers to investigate complex outages hands-free through low-latency full-duplex voice dialogue, automatically correlate error anomalies with pinned Git commits, enforce cryptographic human approval for all mutations, and mathematically verify fixes via before/after regression testing in isolated sandboxes before closing incidents.

---

## Table of Contents

1. [Overview](#1-overview)
2. [Problem Statement & Product Value](#2-problem-statement--product-value)
3. [Application Screenshots](#3-application-screenshots)
4. [Key Capabilities](#4-key-capabilities)
5. [System Architecture](#5-system-architecture)
6. [Agent Harness & Adaptive 3D Routing](#6-agent-harness--adaptive-3d-routing)
7. [Evidence Integrity & Conditional Verification](#7-evidence-integrity--conditional-verification)
8. [Human Steering & Voice Control](#8-human-steering--voice-control)
9. [Governed Remediation & Safe Execution](#9-governed-remediation--safe-execution)
10. [Security Model & Guardrails](#10-security-model--guardrails)
11. [Context, Memory & Selective Caching](#11-context-memory--selective-caching)
12. [Model Context Protocol (MCP) Integration](#12-model-context-protocol-mcp-integration)
13. [Agent-to-Agent (A2A) Interoperability](#13-agent-to-agent-a2a-interoperability)
14. [Practical Usage Examples (Scenarios A/B/C)](#14-practical-usage-examples-scenarios-abc)
15. [Reproducible Local Setup](#15-reproducible-local-setup)
16. [Environment Configuration](#16-environment-configuration)
17. [Evaluation Methodology](#17-evaluation-methodology)
18. [Evaluation Status & Verification Results](#18-evaluation-status--verification-results)
19. [Google Cloud Deployment Guide](#19-google-cloud-deployment-guide)
20. [Repository Structure](#20-repository-structure)
21. [Known Limitations](#21-known-limitations)
22. [License & Attribution](#22-license--attribution)

---

## 1. Overview

CauseCall transforms incident management from fragmented dashboard hunting into an active, verified conversational workflow. Built on a modular architecture with an isolated application sandbox, CauseCall bridges the gap between observability and safe action.

During an active incident, engineers can speak naturally to CauseCall via real-time Gemini Live audio streaming with client-side PCM capture and instantaneous barge-in interruption. Behind the voice gateway, an evidentiary orchestration pipeline correlates runtime error logs with repository ASTs, blame graphs, and runbooks. All proposed external mutations—such as staging remediation artifacts, opening GitHub Pull Requests, or updating Jira tickets—are gated by cryptographic payload digests and single-use challenge phrases. Incident resolution is hard-gated: an incident cannot be marked resolved until an automated before/after regression test passes against the fixed code in the sandbox.

---

## 2. Problem Statement & Product Value

### The Incident Response Crisis
- **Cognitive Overload**: On-call engineers during Sev-1 outages must juggle multiple browser tabs: Grafana dashboards, Datadog traces, GitHub repositories, Slack war rooms, and internal documentation.
- **Context Fragmentation**: Hypotheses discussed in voice bridges are lost, evidence is not systematically collected, and post-mortems rely on human memory.
- **Unverified Interventions**: Under extreme pressure, engineers execute ad-hoc scripts or unverified hotfixes that frequently trigger secondary outages.
- **Delayed Root Cause Discovery**: Telemetry and commit logs contain the root cause, but manual search across disparate systems delays MTTR by tens of minutes.

### The CauseCall Solution
- **Hands-Free Conversational Investigation**: Engineers discuss anomalies aloud while focusing visual attention on live telemetry or team communications.
- **Multi-Modal Cross-Checking**: The system autonomously traverses telemetry, commit diffs, and runbooks to corroborate hypotheses before presenting findings.
- **Guaranteed Human-in-the-Loop Governance**: No autonomous model write operations are permitted. Every change requires an explicit, verified confirmation phrase linked to an immutable hash.
- **Empirical Regression Verification**: Proves the remedy works by executing test suites against the remediated code using identical failure inputs before closing the incident.

---

## 3. Application Screenshots

### Investigation Workspace
The primary interface provides simultaneous voice and typed chat, live evidentiary artifact cards, telemetry logs, and governed action proposals.

![CauseCall Workspace Screen](evidence/screenshots/1440x900-workspace.png)
*Desktop (1440x900): Live multi-turn conversation, real-time log streaming, structured artifact cards, and approval drawer.*

### Incident Ledger & Audit Trail
Real-time incident tracking displaying active incident severity, verified root-cause hypotheses, and cryptographic audit records.

![CauseCall Incidents Screen](evidence/screenshots/1440x900-incidents.png)
*Desktop (1440x900): Incident ledger with state tracking, evidence summaries, and audit trail records.*

### Isolated Simulation Sandbox
Standalone transfers service sandbox for injecting synthetic failures, testing clock skew boundaries, and validating remediated artifacts.

![CauseCall Sandbox Simulation](evidence/screenshots/1440x900-sandbox.png)
*Desktop (1440x900): Sandbox configuration interface with clock boundary presets and synthetic transaction triggers.*

![CauseCall Sandbox Executed](evidence/screenshots/1440x900-sandbox-executed.png)
*Desktop (1440x900): Executed sandbox transaction producing deterministic 500 error, structured JSONL logs, and regression output.*

### Responsive Mobile & Tablet Layouts
Full functional equivalence across viewports with touch-friendly controls, responsive drawers, and zero horizontal scroll.

| Tablet Viewport (768x1024) | Mobile Viewport (360x800) |
|---|---|
| ![Tablet Workspace](evidence/screenshots/768x1024-workspace.png) | ![Mobile Workspace](evidence/screenshots/360x800-workspace.png) |

---

## 4. Key Capabilities

- **Real-Time Bidirectional Voice Streaming**: Full-duplex conversational audio powered by Gemini Live over WebSockets with `AudioWorklet` PCM capture/playback and millisecond barge-in interruption.
- **Degraded Fallback Mode**: Gracefully transitions to text-based interaction when voice credentials or audio devices are unavailable, with clear status indicators.
- **Isolated Sandbox Execution**: Dedicated microservice (`transfers-demo-app`) running deterministic transaction workflows with configurable clock boundaries (`early_morning_ist`, `midday_ist`, `after_cutoff_ist`).
- **Multi-Source Evidence Corroboration**: Ingests and cross-references structured JSONL logs, pinned Git source revisions, and runbook procedures.
- **Cryptographic Action Governance**: Two-phase action proposal engine requiring SHA-256 payload verification, single-use challenge IDs, and exact operator confirmation phrases.
- **Before/After Regression Gating**: Enforces empirical proof of remediation by running automated pytest suites against fixed artifacts with identical failure inputs.
- **Tamper-Evident SHA-256 Audit Trail**: Hash-chained audit ledger logging all utterances, evidence items, approval challenges, and remediation receipts.
- **Model Context Protocol (MCP)**: Native HTTP MCP server mounted at `/mcp` exposing scoped investigation tools to external MCP clients.
- **Agent-to-Agent (A2A) Support**: Discovery-compliant manifest at `/.well-known/agent.json` enabling cross-agent federated troubleshooting.

---

## 5. System Architecture

CauseCall is structured as a modular monolith paired with an isolated sandbox service. The architecture prioritizes operational simplicity, strict isolation, and verifiable data flows.

```mermaid
flowchart TD
    subgraph Client ["Client Interface"]
        UI["React 18 + Tailwind UI"]
        PCM["AudioWorklet PCM Audio"]
        SSE["SSE Event Stream"]
    end

    subgraph Gateway ["API Gateway & Security Layer"]
        AUTH["Auth & Session Manager (Cookie + CSRF)"]
        RATE["Rate Limiter (SlowAPI)"]
        WS["WebSocket Voice Gateway (/api/voice/live)"]
        REST["REST Endpoints (/api/*)"]
        MCP_SRV["Mounted HTTP MCP Server (/mcp)"]
        A2A["A2A Protocol Adapter (/.well-known/agent.json)"]
    end

    subgraph Core ["CauseCall Core Orchestration"]
        LG["LangGraph Workflow Controller"]
        INV["Investigation Manager"]
        ROUTE["Adaptive 3D Routing Engine"]
        VERIFY["Conditional Evidence Verifier"]
        ACTION["Action & Governance Service"]
    end

    subgraph Models ["Intelligence Layer"]
        LIVE["Gemini Live Audio API"]
        REASON["Gemini Reasoning Engine"]
    end

    subgraph Storage ["Persistence Layer"]
        DB[("Dual Backend: Local SQLite / Cloud Firestore")]
        AUDIT[("SHA-256 Chained Audit Ledger")]
    end

    subgraph Sandbox ["Isolated Sandbox Runtime"]
        SB_API["FastAPI Sandbox Service (:8081)"]
        CLOCK["Injected UTC/IST Clock Controller"]
        ARTIFACTS["Immutable Bad / Fixed Code Artifacts"]
        SB_TEST["Automated Regression Runner"]
    end

    subgraph Integrations ["External Systems"]
        GH["GitHub API (PR Generation)"]
        JIRA["Jira API (Ticket Tracking)"]
        GIT["Local Git Repo Inspection"]
    end

    UI <--> PCM
    UI <--> SSE
    PCM <--> WS
    UI <--> REST

    WS <--> LIVE
    REST --> AUTH
    AUTH --> RATE
    RATE --> LG
    MCP_SRV --> INV
    A2A --> INV

    LG <--> INV
    INV --> ROUTE
    ROUTE --> VERIFY
    INV <--> REASON
    LG --> ACTION

    ACTION --> DB
    INV --> DB
    ACTION --> AUDIT

    INV --> SB_API
    INV --> GIT
    ACTION --> GH
    ACTION --> JIRA
    ACTION --> SB_API
    SB_API --> CLOCK
    SB_API --> ARTIFACTS
    SB_API --> SB_TEST
```

---

## 6. Agent Harness & Adaptive 3D Routing

CauseCall does not rely on static prompt chaining or uncontrolled agent swarms. Instead, investigation execution is managed by a structured harness with bounded execution loops:

1. **State Graph Controller**: A thin LangGraph state graph coordinates conversational turns, evidence collection phases, hypothesis generation, and action gating.
2. **Adaptive 3D Routing Engine**: Dynamic evaluation routes investigation tasks across three distinct information dimensions:
   - **Dimension 1 — Telemetry & Runtime Logs**: Scans structured JSONL error logs, extracts request IDs, error codes, stack traces, and anomaly distributions.
   - **Dimension 2 — Source Repository & Revision History**: Inspects the pinned Git commit corresponding to the running deployment, parses ASTs, and calculates commit diffs.
   - **Dimension 3 — Runbooks & Operating Procedures**: Ingests operational documentation, matching observed symptoms against known failure modes, escalation policies, and mitigation steps.
3. **Execution Guardrails**: Hard iteration bounds prevent infinite tool loops. If a hypothesis cannot be confirmed within bounded cycles, the agent flags ambiguity and asks the operator for direction.

---

## 7. Evidence Integrity & Conditional Verification

To prevent AI hallucination during production incidents, CauseCall adheres to strict evidentiary standards:

- **Attributed Assertions**: Claims cite verified evidence artifacts (`app/transfers/cutoff.py`, sandbox log records, pinned Git commit diffs, or attached evidence excerpts).
- **Conditional Independent Verification**: Before presenting a root-cause conclusion, an independent verification node checks whether:
  1. The observed runtime stack trace aligns with the code paths modified in recent commits.
  2. The failure conditions can be deterministically reproduced in the sandbox.
  3. No conflicting evidence exists in system logs.
- **Unverified Hypothesis Tagging**: Any hypothesis lacking dual-source confirmation (telemetry + code) is explicitly tagged as `UNVERIFIED` with identified evidence gaps.

---

## 8. Human Steering & Voice Control

The human operator remains in full command throughout the investigation lifecycle:

- **Immediate Voice Barge-In**: When the engineer speaks, client-side PCM detection and server-side cancellation immediately interrupt model speech generation and clear the audio playback buffer.
- **Natural Language Steering**: Engineers can redirect the investigation at any moment (e.g., *"Ignore the database connection pool, check the timezone conversion around midnight IST"*).
- **Synchronized Visual Feedback**: As the system speaks concise voice summaries, rich evidentiary cards, code diffs, and log excerpts stream to the workspace UI in real time via Server-Sent Events (SSE).
- **Voice Confirmation Safety**: Live voice can summarize proposals and read back challenge details, while mutating execution strictly requires explicit authenticated on-screen operator approval (spoken confirmation alone never executes mutations).

---

## 9. Governed Remediation & Safe Execution

Remediation in CauseCall follows a strict two-phase commit protocol:

```
[Investigation Identifies Root Cause]
                 │
                 ▼
[ActionService Generates Immutable Proposal]
  ├── Canonical JSON Payload
  ├── SHA-256 Payload Digest
  ├── Single-Use Challenge ID
  └── Required Confirmation Phrase
                 │
                 ▼
[Human Reviews in UI Approval Drawer]
  ├── Operator verifies exact changes
  └── Operator submits exact confirmation phrase
                 │
        ┌────────┴────────┐
     [Match]           [Mismatch / Edit]
        │                 │
        ▼                 ▼
[Execute Mutation]   [Proposal Invalidated]
  ├── GitHub PR        └── Must re-propose
  ├── Jira Update
  └── Sandbox Stage
        │
        ▼
[Run Before/After Regression Test]
        │
  ┌─────┴─────┐
[Pass]     [Fail]
  │           │
  ▼           ▼
[Allow]    [Block Incident Closure]
[Closure]
```

### Key Safety Invariants
1. **Separation of Read and Write**: Read tools run autonomously during investigation. All mutating operations require human approval.
2. **Edit-Invalidates-Proposal**: Any alteration to proposed parameters immediately voids the challenge ID, requiring a fresh proposal.
3. **Optimistic Locking**: Incident and action revision numbers prevent race conditions or replay attacks.
4. **Per-Effect Idempotency**: Each external operation records a unique idempotency marker to prevent duplicate PRs or tickets during network retries.
5. **Mandatory Regression Verification**: An incident cannot transition to `RESOLVED` until automated regression tests pass against the fixed code using the original failure input.

---

## 10. Security Model & Guardrails

- **Non-Root Container**: Container runs under a dedicated `causecall` system user (`UID 10001`), keeping runtime writable state scoped to `/app/data`.
- **Zero Embedded Credentials**: All credentials are supplied via environment variables or Google Cloud Secret Manager. No keys are written to disk or logs.
- **Double-Layer Authentication**:
  - Web UI: Signed `HttpOnly`, `SameSite=Lax` session cookies with CSRF token verification.
  - API / MCP: Scoped Bearer authentication tokens.
- **Tenant Isolation**: All database queries, incident records, and audit chains are scoped to the active tenant ID.
- **Automated PII Scrubbing**: Log streams and user prompts pass through automated PII scrubbers (redacting API keys, bearer tokens, passwords, and private identifiers) before processing or indexing.
- **Rate Limiting & Body Limits**: Endpoints are protected by SlowAPI rate limits, a `64 KB` default request-body ceiling, and a `2 MB` per-file upload limit on `/api/ingest/upload` (`5` files / `10 MB` per investigation).
- **Private Sandbox Isolation**: The sandbox service runs with internal-only networking (`--no-allow-unauthenticated` in Cloud Run) and contains zero external write credentials.

---

## 11. Context, Memory & Selective Caching

- **Context Window Management**: Multi-turn conversations are automatically compressed into structured evidentiary frames, preserving critical causal links while preventing context exhaustion.
- **Dual Persistence Architecture**:
  - **Local Development**: SQLite in WAL mode with `BEGIN IMMEDIATE` transaction semantics for local concurrency.
  - **Hosted Production**: Google Cloud Firestore Native with atomic transactional CAS updates.
- **Selective AST Caching**: Repository abstract syntax trees and runbook procedures are cached in an in-memory LRU cache, keyed by commit SHA, ensuring immediate response without redundant disk I/O.

---

## 12. Model Context Protocol (MCP) Integration

CauseCall embeds a compliant Model Context Protocol (MCP) server mounted directly at `/mcp`:

- **Supported Transports**: Streamable HTTP transport supporting standard JSON-RPC 2.0 frames.
- **Protocol Lifecycle**: Supports `initialize`, `tools/list`, and `tools/call`.
- **Exposed Tools (9 read/propose tools)**:
  - `list_incidents`: List tenant-scoped incidents.
  - `get_incident`: Retrieve full incident state and causal report.
  - `query_runtime_logs`: Fetch and filter structured error logs from the sandbox or runtime telemetry.
  - `get_transaction_record`: Inspect transaction records associated with an incident.
  - `inspect_git_commit`: Inspect pinned Git repository diffs, files, and blame history.
  - `search_runbooks`: Search operational runbooks by symptom keywords.
  - `retrieve_resolution`: Retrieve scoped verified remediation summaries.
  - `investigate_incident`: Execute a scoped investigation turn (reviewer role with `incidents:write`).
  - `propose_action`: Create an unexecuted `ActionProposal` awaiting on-screen human approval.
- **Governance Gate**: All mutating MCP tools generate proposals; none can bypass the human approval requirement.

---

## 13. Agent-to-Agent (A2A) Interoperability

CauseCall supports the Agent-to-Agent (A2A) communication standard for federated enterprise multi-agent workflows:

- **Discovery Endpoint**: Exposes the standard agent manifest at `/.well-known/agent.json` declaring agent identity, capabilities, and interface schemas.
- **Scoped Interaction**: Inbound A2A interactions are restricted to read-only evidentiary queries by default.
- **Audit Compliance**: All A2A interactions are logged to the tamper-evident SHA-256 audit ledger with caller agent identification.

---

## 14. Practical Usage Examples (Scenarios A/B/C)

### Scenario A: Timezone Cutoff Boundary Failure
- **Problem**: Early-morning IST transfer requests (`00:00–01:00 IST`) fail in the isolated transfers sandbox (`transfers-demo-app`) due to a UTC vs IST cutoff check.
- **CauseCall Workflow**:
  1. Operator launches Scenario A neutrally from the workspace (no hardcoded culprit filenames shown ahead of investigation).
  2. CauseCall collects runtime logs from the sandbox, inspects `app/transfers/cutoff.py` at the deployed commit, and searches operational runbooks.
  3. Conditional independent verification cross-checks the hypothesis and emits a structured evidentiary card plus an `ActionProposal` for staging `fixed` / creating remediation artifacts.
  4. Operator explicitly approves on-screen in the Approval Card with challenge/revision/hash binding, stages the fix, runs before/after regression tests, and resolves the incident.

### Scenario B: Daily Limit / Tiered Fee Anomaly
- **Problem**: High-value or fee-sensitive transfers fail or miscalculate under limit/rounding rules in `transfers-demo-app` (`app/transfers/daily_limit.py`, `app/transfers/calculator.py`).
- **CauseCall Workflow**:
  1. CauseCall correlates sandbox failure logs with ledger calculations (`Decimal` `ROUND_HALF_UP`) and repository source diffs.
  2. Produces dual-source verified findings or flags ambiguity if evidence conflicts.
  3. Operator reviews proposed remediation on-screen, runs deterministic regression verification against the active staged module, and confirms resolution.

### Scenario C: Custom Operator Incident & Multi-Modal Attachments
- **Problem**: Operator encounters a novel outage or non-sandbox issue described via freeform text or voice.
- **CauseCall Workflow**:
  1. Operator opens the inline `"New Incident"` composer, enters incident details, and attaches up to `5` files (`.log`, `.json`, `.py`, `.ts`, `.js`, `.sql`, `.yaml`, `.xml`, `.md`, `.png`).
  2. CauseCall quarantines untrusted content, routes adaptively (`direct` / `routine` / `complex`), and supports active operator steering (`Pause`, `Resume`, `Stop`, or redirect instructions).
  3. Even without remediation targets configured, CauseCall delivers an evidence-cited root-cause report exportable via `/report`.

---

## 15. Reproducible Local Setup

### Prerequisites
- **Python**: 3.11+
- **Node.js**: 20+ (with npm 10+)
- **Git**: Installed and available in PATH

### Step 1: Clone and Configure Environment
```bash
git clone https://github.com/mahesh-mettireddy/causecall.git
cd causecall
cp .env.example .env
```

### Step 2: Set Up Python Virtual Environment
```bash
python -m venv .venv

# On Linux/macOS:
source .venv/bin/activate

# On Windows (PowerShell):
.\.venv\Scripts\Activate.ps1

# Install pinned production dependencies
pip install --no-cache-dir -r requirements.lock
```

### Step 3: Build Frontend Assets
```bash
cd ui
npm ci
npm run build
cd ..
```

### Step 4: Start Services

#### Terminal 1 — Isolated Transfers Sandbox (:8081)
```powershell
$env:PORT = "8081"
$env:SANDBOX_DEFAULT_ARTIFACT = "bad"
$env:SANDBOX_SHARED_SECRET = "dev-sandbox-secret"
python -m uvicorn app.main:app --app-dir transfers-demo-app --host 127.0.0.1 --port 8081
```

#### Terminal 2 — CauseCall Application Server (:8080)
```powershell
$env:PORT = "8080"
$env:CAUSECALL_MODE = "local"
$env:STATE_BACKEND = "sqlite"
$env:SANDBOX_URL = "http://127.0.0.1:8081"
$env:SANDBOX_SHARED_SECRET = "dev-sandbox-secret"
python -m uvicorn api.main:app --host 127.0.0.1 --port 8080
```

Open `http://127.0.0.1:8080` in Chrome or Edge.

---

## 16. Environment Configuration

All configuration is managed through environment variables:

| Variable | Default | Purpose / Security Notes |
|---|---|---|
| `PORT` | `8080` | Port for the CauseCall application server |
| `CAUSECALL_MODE` | `local` | `local` (SQLite, dev routes) or `live` (Firestore, strict auth) |
| `CAUSECALL_EXECUTION_MODE` | `local` | Execution mode for agent orchestration |
| `STATE_BACKEND` | `sqlite` | `sqlite` for local development or `firestore` for Google Cloud |
| `CAUSECALL_SQLITE_PATH` | `data/causecall.db` | Path to local SQLite database file |
| `SANDBOX_URL` | `http://127.0.0.1:8081` | Base URL of the isolated transfers sandbox service |
| `SANDBOX_SHARED_SECRET` | *(unset)* | Shared secret for sandbox authentication |
| `SANDBOX_DEFAULT_ARTIFACT` | `bad` | Initial sandbox code version (`bad` or `fixed`) |
| `GOOGLE_GENAI_USE_VERTEXAI` | `false` | Set `true` to use Vertex AI rather than Google AI Studio |
| `GOOGLE_CLOUD_PROJECT` | `causecall` | Target Google Cloud project identifier |
| `GOOGLE_CLOUD_LOCATION` | `global` | Cloud location for Vertex AI API access |
| `GEMINI_LIVE_LOCATION` | `asia-south1` | Region for Gemini Live bidirectional audio streaming |
| `FIRESTORE_PROJECT` | `causecall` | Google Cloud project for Firestore Native database |
| `CAUSECALL_EVIDENCE_BUCKET` | `causecall-evidence-artifacts` | Private Cloud Storage bucket for evidence storage (also checks legacy `CAUSECALL_GCS_BUCKET`) |
| `GEMINI_API_KEY` | *(unset)* | Google AI Studio API key (leave empty if using ADC) |
| `GEMINI_TEXT_MODEL` | `gemini-4-hydrogen` | Model ID for text generation and structured reasoning |
| `GEMINI_PRO_MODEL` | `gemini-4-argon` | Model ID for complex multi-step reasoning |
| `GEMINI_LIVE_MODEL` | `gemini-3.8-live` | Model ID for bidirectional Live audio streaming |
| `VOICE_ENABLED` | `true` | Toggle voice streaming functionality |
| `GITHUB_TOKEN` | *(unset)* | GitHub personal access token for PR generation |
| `GITHUB_REPO` | `mahesh-mettireddy/causecall` | Target repository for remediation PRs |
| `JIRA_BASE_URL` | *(unset)* | Base URL for Jira Cloud integration |
| `JIRA_PROJECT` | *(unset)* | Target Jira project key |
| `JIRA_EMAIL` | *(unset)* | Jira account email |
| `JIRA_API_TOKEN` | *(unset)* | Jira Cloud API token |
| `CAUSECALL_REVIEWER_ACCESS_CODE` | *(unset)* | Optional access code for reviewer sessions |
| `CAUSECALL_SESSION_SECRET` | *(unset)* | Secret key for signing session cookies |
| `CAUSECALL_CORS_ORIGINS` | `http://localhost:5173,http://localhost:8080` | Allowed CORS origins (comma-separated) |
| `DEMO_QUOTA_TURNS` | `40` | Maximum conversation turns per demo session |
| `DEMO_QUOTA_VOICE_SECONDS` | `600` | Maximum voice audio seconds per demo session |
| `CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES` | `false` | Explicit toggle to enable development routes |

---

## 17. Evaluation Methodology

CauseCall is verified using an automated, multi-tiered testing strategy:

1. **Deterministic Test Suite (`pytest -q`)**: Unit and integration tests covering Pydantic contracts, storage backends, LangGraph workflow execution, voice gateway lifecycle, action governance, and security boundaries.
2. **Static & Syntax Verification**: Python script compilation (`py_compile`), TypeScript compilation (`tsc --noEmit`), and shell syntax validation (`bash -n`, PowerShell scriptblock analysis).
3. **Secret & License Hygiene Scanning (`scripts/secret_license_scan.py`)**: Automated repository scanner verifying zero exposed credentials, private keys, or sensitive patterns, and confirming license and notice file integrity.
4. **Environment & Tooling Preflight (`scripts/preflight_check.py`)**: Automated verification of Python runtime, Node/npm tools, gcloud CLI, Docker daemon, and provider access status.
5. **Live End-to-End Smoke Testing (`scripts/smoke_e2e.py`)**: 14 automated integration checks against running services verifying health probes, agent discovery, CSRF protection, sandbox error generation, SSE streaming, action approval flow, and MCP protocol compliance.
6. **Cross-Viewport Browser QA (`scripts/run_browser_qa.py`)**: Playwright automation verifying visual rendering, zero horizontal overflow, and interactive functionality across 1440x900, 768x1024, and 360x800 viewports.

---

## 18. Evaluation Status & Verification Results

All verification outcomes are reported directly from executed test runs:

- **Local Automated Test Suite**:
  - `pytest -q --import-mode=importlib`: **331 passed, 0 failed, 0 skipped** in `168.30s` (deterministic/mocked; `PYTEST_CURRENT_TEST` + `CAUSECALL_ALLOW_PAID_EVAL=false` + `CAUSECALL_MAX_EVAL_MODEL_CALLS=0` enforce zero accidental paid API calls).
  - Sandbox test suite (`transfers-demo-app`): **8 passed, 0 failed** in `2.08s` (verifying clock injection, `Decimal ROUND_HALF_UP`, active-state regression, tenant-scoped logs, and Firestore `db_path=None` passthrough).
  - Security & reliability benchmarks (`evals/run_benchmarks.py`): **25/25 passed** (`PII Egress 8/8`, `SSRF Block 9/9`, `Telemetry/ROI Determinism 4/4`, `Deterministic Baseline & Failover 4/4`; offline executed assertions with `CAUSECALL_MAX_EVAL_MODEL_CALLS=0`).
- **Bounded Live Vertex AI Evaluation (`evidence/live-vertex-eval.json`)**:
  - Executed `S01` + `S11` matched 3-arm pipeline against `vertex_ai` (`project=causecall`, `location=global`, `gemini-4-hydrogen` & `gemini-4-argon`), preserved without reruns:
    - **Arm A (Hydrogen Routine Pass, budget capped at 8, no Argon escalation)**: `root_cause_hit_rate=0.5`, `false_conclusion_rate=0.5`, `citation_validity=0.967`, `avg_latency_ms=24518.53`, `avg_tokens=3521.0`, `avg_cost_usd=$0.000517`, `goldfish_invoked=false` (`S01` missed root cause under Hydrogen-only budget constraint).
    - **Arm B (Adaptive 3D Routing)**: `root_cause_hit_rate=1.0`, `false_conclusion_rate=0.0`, `citation_validity=0.967`, `avg_latency_ms=65398.44`, `avg_tokens=2888.5`, `avg_cost_usd=$0.00353`, `goldfish_invoked=false`.
    - **Arm C (Adaptive + Conditional Goldfish)**: `root_cause_hit_rate=1.0`, `false_conclusion_rate=0.0`, `citation_validity=0.967`, `avg_latency_ms=34266.63`, `avg_tokens=3428.5`, `avg_cost_usd=$0.003943`, `S01 goldfish=agreed`, `S11 goldfish=disputed` (`held_out_test_hit_rate=null`).
- **Live Public Production Deployment (`https://causecall-staging-vwwtwgefpa-el.a.run.app`, Revision `causecall-staging-00024-jr2`, Commit `761115b`)**:
  - **Live E2E Smoke (`scripts/smoke_e2e.py --timeout 240`)**: **14/14 checks passed** (`healthz`/`readyz` with live `vertex_ai` & `gemini-3.8-live`, A2A discovery manifest, unauth `401`, isolated visitor session, `CutoffExceededException` reproduction, live Vertex AI turn `35834ms` + SSE live/replay, proposal edit/reject/approve + Firestore receipt, MCP `initialize` + 9 tools + `401` guard).
  - **Live Playwright Browser QA (`scripts/run_browser_qa.py`)**: **PASS** across Desktop (`1440x900` `969ms`), Tablet (`768x1024` `687ms`), and Mobile (`360x800` `674ms`), `0` console/page errors, `0` horizontal overflow, keyboard Tab navigation verified, live sandbox UI execution verified.
  - **Live Production Acceptance, Security & Quotas (`evidence/prod-acceptance-results.json`)**: Verified multi-tenant visitor isolation, attachment PII scrubbing, `403` visitor external write block, before/after `/verify` regression closure against Firestore sandbox state (`before_ok=false` -> `after_ok=true`), private GCS export (`gs://causecall-evidence-125491612693`), hardened `/docs`/`/redoc`/`/openapi.json` (`404`), `/api/eval/results` (`403`), private sandbox (`403`), live `gemini-3.8-live` status, and non-redeploy runtime quota tightening + kill switch.
- **Secret & License Scan (`scripts/secret_license_scan.py`)**: **PASS** (`325` tracked files scanned, `9` allowlisted test canaries, `0` findings; MIT `LICENSE` and `NOTICE` preserved).
- **Manual Voice Audio UAT (`docs/MANUAL_VOICE_EVALUATION.md`)**: `PENDING_MANUAL` for human live microphone tests (`MVC-04..08`, `MVC-11..13`) on `https://causecall-staging-vwwtwgefpa-el.a.run.app` (automated WebSocket `gemini-3.8-live`, barge-in, durable voice leases, and non-mutating approval policy pass).

---

## 19. Google Cloud Deployment Guide & Runtime Controls

CauseCall is deployed live in Google Cloud Run (`asia-south1`, project `causecall`) with zero-login isolated visitor access on the public shell and strictly private IAM invocation on `causecall-sandbox-staging`.

```mermaid
flowchart LR
    subgraph Internet ["Public Ingress"]
        Client["Browser Client"]
    end

    subgraph GCP ["Google Cloud Project (causecall)"]
        subgraph CloudRun ["Cloud Run (asia-south1)"]
            Main["causecall-staging (Public Shell)\n--allow-unauthenticated\nmin: 0, max: 1\nconcurrency: 20"]
            Sandbox["causecall-sandbox-staging (Private)\n--no-allow-unauthenticated\nmin: 0, max: 1"]
        end

        subgraph Managed ["Managed Services"]
            FS[("Firestore Native\nDatabase: (default)\nLocation: asia-south1")]
            SM["Secret Manager\n(Session & Sandbox Secrets)"]
            GCS[("Cloud Storage\nPrivate Evidence Bucket")]
            VERTEX["Vertex AI\nLocation: global / asia-south1"]
            AR["Artifact Registry\nDocker Repo: causecall"]
        end
    end

    Client -->|HTTPS :8080| Main
    Main -->|IAM Auth Token| Sandbox
    Main --> FS
    Main --> SM
    Main --> GCS
    Main --> VERTEX
```

### Live Endpoints & Provenance (`761115b`)
- **Public Shell URL**: `https://causecall-staging-vwwtwgefpa-el.a.run.app` (`causecall-staging-00024-jr2`)
- **Private Sandbox URL**: `https://causecall-sandbox-staging-vwwtwgefpa-el.a.run.app` (`causecall-sandbox-staging-00008-hcb`, `--no-allow-unauthenticated`)
- **Cloud Build & CI**: Cloud Build `74fff5f7-e6f3-4282-90f9-d41308a03793` (`SUCCESS`); GitHub CI Run `47549962873` (`success`)

### Deployment Commands

#### Option A: PowerShell (Windows)
```powershell
./scripts/deploy_gcp.ps1 `
    -ProjectId "causecall" `
    -Region "asia-south1" `
    -CloudLocation "global" `
    -LiveLocation "asia-south1" `
    -EvidenceBucket "causecall-evidence-125491612693" `
    -AllowUnauthenticated `
    -SkipApiEnable
```

#### Option B: Bash (Linux / macOS)
```bash
./scripts/deploy_gcp.sh \
    --project-id "causecall" \
    --region "asia-south1" \
    --create-firestore
```

### Runtime Quota Controls & Emergency Operations (Zero Redeploy)
All 10 consumption limits reside in Firestore `config/runtime_quotas` (see `docs/PUBLIC_RELEASE.md`) and take effect immediately across Cloud Run while preserving consumption history and audit receipts:

```powershell
# Inspect active quotas & daily usage counters
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall

# Switch dynamically between generous testing/demo allowances and sustainable production limits
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset testing
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset sustainable

# Emergency software kill switch (immediately blocks active sessions, WebSockets & AI calls with HTTP 503/1008)
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset lockdown
```

- **Zero-Instance Scale to Zero**: Both services configure `--min-instances=0` to ensure zero idle compute cost when inactive.
- **Emergency Hard Stop (Zero Instances)**:
  ```bash
  gcloud run services update causecall-staging --max-instances=0 --region asia-south1 --project causecall
  ```
- **Instant Rollback**:
  ```bash
  gcloud run services update-traffic causecall-staging --to-revisions PREVIOUS_REVISION=100 --region asia-south1 --project causecall
  ```

---

## 20. Repository Structure

```
causecall/
├── api/                             # FastAPI application gateway & routes
│   ├── auth.py                      # Session authentication & CSRF enforcement
│   ├── chat.py                      # Multi-turn REST investigation endpoints
│   ├── voice_live.py                # Gemini Live WebSocket gateway
│   ├── a2a.py                       # Agent-to-Agent discovery & protocol adapter
│   └── main.py                      # Application lifespan, CORS, and MCP mounting
├── causecall/                       # Core domain logic & interfaces
│   ├── contracts.py                 # Pydantic data models & event schemas
│   ├── ports.py                     # Hexagonal port definitions (Storage, Actions)
│   ├── store.py                     # Dual persistence (SQLite WAL & Firestore Native)
│   ├── workflow.py                  # LangGraph investigation controller
│   ├── action_service.py            # Governed two-phase action proposal engine
│   ├── tool_registry.py             # Streamable HTTP MCP server implementation
│   └── integrations/                # External adapters (Sandbox, GitHub, Jira)
├── engine/                          # Investigation & analysis engine
│   ├── orchestrator.py              # InvestigationManager multi-modal coordinator
│   └── adapters/                    # Telemetry and repository inspection adapters
├── transfers-demo-app/              # Isolated transfers service sandbox
│   ├── app/                         # FastAPI sandbox service implementation
│   ├── artifacts/                   # Immutable code snapshots (bad/ vs fixed/)
│   └── tests/                       # Automated sandbox regression test suite
├── ui/                              # React 18 + Tailwind CSS frontend
│   ├── src/                         # Application components & state hooks
│   ├── public/                      # Static assets & AudioWorklet PCM processor
│   └── package.json                 # Frontend dependencies and build configuration
├── scripts/                         # Operational & deployment automation
│   ├── deploy_gcp.ps1               # Parameterized Google Cloud Run deploy (PowerShell)
│   ├── deploy_gcp.sh                # Parameterized Google Cloud Run deploy (Bash)
│   ├── preflight_check.py           # Environment, tooling, and credential preflight
│   ├── smoke_e2e.py                 # Automated 14-point live integration smoke test
│   ├── run_browser_qa.py            # Multi-viewport Playwright browser QA harness
│   └── secret_license_scan.py       # Secret hygiene and license attribution scanner
├── docs/                            # Technical specifications & architecture records
│   ├── ARCHITECTURE.md              # Detailed architecture specifications & ADR log
│   ├── DEPLOYMENT.md                # Deployment runbooks & rollback procedures
│   └── REQUIREMENTS_TRACEABILITY.md # Traceability matrix for system requirements
├── evidence/                        # Verification artifacts & screenshots
│   └── screenshots/                 # Captured multi-viewport application screenshots
├── Dockerfile                       # Multi-stage production container definition
├── docker-compose.yml               # Local two-container orchestration
├── requirements.txt                 # Abstract Python package requirements
├── requirements.lock                # Pinned cross-platform production lockfile
├── LICENSE                          # MIT License
└── NOTICE                           # Upstream attribution and copyright notice
```

---

## 21. Known Limitations

- **Live Voice Connectivity**: Gemini Live bidirectional audio streaming (`WS /api/voice/live`) requires an unrestricted browser microphone permission grant and active WebSocket connectivity to Vertex AI (`us-central1` live endpoint). Headless/managed browsers without microphone hardware cannot complete end-to-end human speech capture, so live voice audio & barge-in require manual microphone verification in a standard browser; when mic capture is unavailable or denied, CauseCall transitions cleanly to text mode.
- **External Write Credentials**: GitHub PR and Jira ticket mutations require active operator tokens (`GITHUB_TOKEN`, `JIRA_API_TOKEN`). In the absence of credentials, external actions fail closed with clear diagnostics.
- **Runtime Quotas & Session Lifetimes**: Visitor sessions enforce bounded absolute (`CAUSECALL_SESSION_TTL_SECONDS`, default `1800s`) and idle (`CAUSECALL_SESSION_IDLE_SECONDS`, default `600s`) lifetimes alongside Firestore runtime-configurable visitor/voice/model quotas (`scripts/manage_quotas.py`).
- **In-Memory AST Cache Scope**: AST caches are in-memory and instance-local; multi-instance horizontal scaling relies on Firestore Native for authoritative incident, session, quota, and audit-chain state.

---

## 22. License & Attribution

CauseCall is licensed under the **MIT License**.

See [LICENSE](LICENSE) and [NOTICE](NOTICE) for complete licensing terms and upstream attribution.
