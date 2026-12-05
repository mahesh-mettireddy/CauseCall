# CauseCall System Architecture & Decision Records

## 1. System Overview

CauseCall is an automated incident root-cause analysis and governed remediation platform. The architecture implements a modular FastAPI application service accompanied by a strictly isolated demo target sandbox (`transfers-demo-app`).

The platform orchestrates multi-modal incident investigation across logs, distributed traces, metrics, and source code repositories. It pairs Gemini models for multi-agent reasoning with deterministic programmatic verification, human challenge-response approval gates, and governed pull-request remediation.

```mermaid
flowchart TD
    subgraph UI ["User Experience Layer"]
        RW["React Incident Workspace\n(Voice / Chat / Evidence Canvas / Action Ledger)"]
    end

    subgraph GW ["FastAPI Application Gateway"]
        AUTH["Authentication & Tenant Scope"]
        WS["WebSocket & SSE Streaming"]
        MCP["Model Context Protocol (MCP) Mount"]
        A2A["Agent-to-Agent (A2A) Adapter"]
    end

    subgraph VOICE ["Real-time Voice Pipeline"]
        GLA["Gemini Live Audio Adapter\n(Bidirectional PCM Streaming)"]
        VAD["Voice Activity Detection & Interruption Guard"]
    end

    subgraph ORCH ["Incident Orchestration Engine"]
        FSM["Conversation & Stage Controller\n(Deterministic State Graph)"]
        CACHE["Selective Context Caching Engine"]
    end

    subgraph AGENTS ["Diagnostic Multi-Agent System"]
        TRIAGE["Telemetry & Alert Ingestion"]
        LOGS["Log & Trace Correlator"]
        CODE["Git Diff & AST Inspector"]
        HYPO["Hypothesis Evaluator"]
    end

    subgraph VERIF ["Deterministic Independent Verification"]
        SHADOW["Shadow Verification Engine\n(Independent Model + Rule Checker)"]
        DIFF["Patch Analysis & Boundary Validator"]
    end

    subgraph REMED ["Governed Remediation & Action Engine"]
        GATE["Challenge-Response Approval Gate"]
        LEDGER["Persistent Idempotency Ledger"]
        EXEC["Operation Broker\n(GitHub PRs, Jira Updates, Sandbox Retest)"]
    end

    subgraph STORAGE ["Durable State"]
        DB[("Firestore (Cloud) / SQLite (Local)")]
        EVID[("Cloud Storage Evidence Bucket")]
    end

    subgraph TARGET ["Isolated Sandbox & Providers"]
        SANDBOX["Transfers Demo Sandbox\n(FastAPI :8081 / Local SQLite)"]
        GITHUB["GitHub API (PR Creation)"]
        JIRA["Jira Cloud (Issue Updates)"]
        GEMINI["Google Cloud Vertex AI / Gemini API"]
    end

    RW <--> WS
    RW <--> GLA
    WS --> AUTH
    AUTH --> FSM
    MCP --> FSM
    A2A --> FSM
    GLA <--> VAD
    VAD <--> FSM

    FSM --> CACHE
    FSM --> AGENTS
    AGENTS --> LOGS & CODE & HYPO
    AGENTS --> VERIF

    VERIF --> GATE
    GATE --> LEDGER
    LEDGER --> EXEC

    EXEC --> SANDBOX
    EXEC --> GITHUB
    EXEC --> JIRA

    FSM --> DB
    EXEC --> DB
    VERIF --> EVID
    AGENTS -.-> GEMINI
```

---

## 2. Architectural Boundaries & Ownership

### 2.1 Gateway, Session & Protocol Invariants
- The FastAPI gateway enforces tenant isolation, origin validation, authentication, and rate limiting across all incoming channels (HTTP REST, WebSocket, Server-Sent Events, MCP, and A2A).
- Voice, text chat, and external agent integrations invoke the same internal domain services. Neither duplicate business logic nor simulated network loopbacks are permitted.
- The Model Context Protocol (MCP) server mounts directly within the gateway process, serving typed tool definitions (log query, trace lookup, sandbox status, pull request dispatch) over JSON-RPC 2.0 without requiring a separate network fleet.

### 2.2 Orchestration vs. Diagnostic Specialists
- Conversation lifecycle, stage transitions, and dialogue turns are owned by an explicit deterministic state graph.
- Diagnostic agents execute structured tool calls against telemetry, log databases, and Git revision trees. Agents produce structured evidence artifacts (`DiagnosticReport`, `EvidenceItem`, `RootCauseHypothesis`), which are committed to durable incident storage.
- Diagnostic specialists never mutate external systems directly. Remediation operations are routed exclusively through the Governed Remediation Service.

### 2.3 Dual Persistence Strategy: Cloud Firestore & Local SQLite
- In cloud deployments, Google Cloud Firestore provides durable document storage with optimistic concurrency control for incidents, evidence artifacts, and action approvals.
- For local development and air-gapped evaluation, an in-process SQLite storage adapter provides identical ACID semantics, transactional operations, and schema compatibility without external database infrastructure.
- Evidence artifacts (memory dumps, profiling charts, raw stack traces) are stored in Google Cloud Storage (`CAUSECALL_EVIDENCE_BUCKET`) in cloud environments, falling back to atomic local disk storage in development.

### 2.4 Deterministic Human Approval Gate & Idempotency Ledger
- All state-changing operations (such as creating a GitHub pull request, generating a Jira ticket, or running a remediation script in the sandbox) require explicit human confirmation.
- The approval gate issues a cryptographic challenge (or unique confirmation token) requiring exact match verification.
- Every operation execution is backed by an Idempotency Ledger tracking `incident_id`, `idempotency_key`, parameters, execution status, and external receipt hashes. Re-submitting an identical request yields the recorded receipt without side effects.

### 2.5 Real-Time Voice Pipeline
- Bidirectional low-latency audio is streamed over WebSockets directly to the Gemini Live API using official Google GenAI client protocols (`gemini-3.8-live`).
- Voice Activity Detection (VAD) handles barge-in and audio interruption automatically: incoming user audio halts queued server-side audio playback instantly.
- Text read-back of proposed remediation actions is strictly verified: spoken confirmation prompts correspond character-for-character to the pending action proposal.

---

## 3. Architectural Decision Records (ADRs)

| ADR | Decision | Rationale & Alternatives Considered |
|---|---|---|
| **ADR-01** | **Modular Monolith Architecture** | A unified FastAPI service containing the API gateway, orchestration graph, MCP mount, and static frontend bundle avoids microservice deployment complexity, IPC serialization latency, and operational fragility while maintaining strict internal module separation. |
| **ADR-02** | **Pinned Contract Domain Modeling** | Domain contracts (`IncidentState`, `EvidenceItem`, `ActionProposal`, `Receipt`) are defined using strict Pydantic schemas. Cross-layer boundaries communicate exclusively through validated schemas, preventing runtime payload drift. |
| **ADR-03** | **Deterministic Stage Graph Orchestration** | Incident analysis follows an explicit finite state graph (`TRIAGE` → `ANALYSIS` → `VERIFICATION` → `PROPOSAL` → `APPROVAL` → `EXECUTION` → `RESOLVED`). State machines eliminate non-deterministic conversational loops and ensure reproducible workflows. |
| **ADR-04** | **Native Gemini Live Audio SDK** | Bidirectional real-time voice streaming utilizes the official Google GenAI SDK directly over WebSocket connections, bypassing third-party media gateway frameworks to minimize transport overhead and deployment dependencies. |
| **ADR-05** | **In-Process MCP Protocol Mount** | The Model Context Protocol (MCP) server is mounted directly into the FastAPI application, enabling standardized AI tool discovery and dispatch without running a secondary standalone server. |
| **ADR-06** | **Dual Persistence Adapter (Firestore / SQLite)** | Abstract storage repository interfaces allow hosted production instances to leverage Cloud Firestore for scalable multi-instance persistence, while local workstations and offline test runs seamlessly utilize local SQLite databases. |
| **ADR-07** | **Governed Pull Request & Sandbox Boundary** | Code patches are never applied directly to production environments. Remediations are applied to an isolated test sandbox, verified via integration test suites, and exported exclusively as authored GitHub pull requests subject to engineer code review. |
| **ADR-08** | **Typed React Workspace Catalogue** | The frontend uses structured, typed React components for evidence visualization, log diffing, and action confirmation, avoiding dynamic un-sanitized HTML rendering and minimizing XSS attack surfaces. |
| **ADR-09** | **Persistent Idempotency Operation Ledger** | External operations (Git commits, PR creation, Jira tracking) record cryptographically indexed idempotency keys in persistent storage prior to execution, preventing accidental duplicate actions across network retries. |
| **ADR-10** | **Multi-Modal Diagnostic Workflows** | The system natively ingests structured JSON logs, OpenTelemetry trace spans, CPU/memory timeseries metrics, and Git AST diffs into diagnostic context, providing comprehensive cross-layer incident correlation. |
| **ADR-11** | **Agent-to-Agent (A2A) Interoperability** | Standardized A2A endpoints allow enterprise orchestration agents to query incident status and trigger diagnostic runs through authenticated, scoped interfaces adhering to least-privilege principles. |
| **ADR-12** | **Least-Privilege Credential Isolation** | Target sandboxes run in separate operating system processes and network namespaces without access to GitHub or Jira credentials. Remediation broker credentials reside exclusively within the core service boundary. |
| **ADR-13** | **Transparent Operational Status Badging** | The user interface prominently displays operational modes (`LIVE_CLOUD`, `REPLAY_LOCAL`, `SIMULATED_DEGRADED`), ensuring engineers have clear visibility into whether actions impact live cloud infrastructure or local sandboxes. |
| **ADR-14** | **Selective Context Caching** | Large immutable diagnostic artifacts (such as repository source trees, API specifications, and baseline system documentation) leverage Gemini context caching with strict TTL management to minimize API latency and token consumption. |

---

## 4. Incident Lifecycle State Machine

```mermaid
stateDiagram
    [*] --> DETECTED: Telemetry Anomaly / User Alert
    DETECTED --> INVESTIGATING: Ingest Logs & Spans
    INVESTIGATING --> HYPOTHESIZING: Correlate Code & Metrics
    HYPOTHESIZING --> VERIFYING: Run Independent Verification
    
    state VERIFYING {
        [*] --> CheckEvidence
        CheckEvidence --> ASTValidation: Structural Diff Check
        ASTValidation --> ShadowTest: Reproduce in Sandbox
        ShadowTest --> [*]
    }

    VERIFYING --> PROPOSED: Verification Passed (Confidence >= 0.85)
    VERIFYING --> INVESTIGATING: Verification Failed / New Clues

    PROPOSED --> AWAITING_APPROVAL: Issue Challenge Token
    AWAITING_APPROVAL --> EXECUTING: Engineer Approves (Token Valid)
    AWAITING_APPROVAL --> CANCELLED: Engineer Rejects / Modifies

    EXECUTING --> VALIDATING_FIX: Run Regression Suite in Sandbox
    VALIDATING_FIX --> RESOLVED: Regression Suite Passes (PR Created)
    VALIDATING_FIX --> INVESTIGATING: Regression Suite Fails

    RESOLVED --> [*]
    CANCELLED --> [*]
```

### Lifecycle Progression Rules
1. **Detection & Ingestion**: Incidents originate from incoming alerts, HTTP webhooks, or direct voice/chat problem statements. The incident record is initialized with unique tracking metadata.
2. **Investigation & Correlation**: Diagnostic specialists query targeted log windows, trace spans, and recent Git commits. Every diagnostic finding is recorded as an immutable `EvidenceItem` with source URIs and cryptographic checksums.
3. **Independent Verification**: A separate verification step validates that proposed root causes explain observed anomalies and that the proposed remediation does not introduce breaking API changes or syntax violations.
4. **Action Proposal & Challenge**: The system formulates a remediation proposal (e.g., specific code diff, rollback command, or configuration adjustment). A unique confirmation token is presented to the on-call engineer.
5. **Human Approval**: The engineer must explicitly confirm the action via voice command ("Confirm action 8F2B") or interactive workspace button. Unapproved actions expire automatically.
6. **Execution & Idempotency**: The action broker records the intent in the Idempotency Ledger, applies the patch to the target sandbox, runs automated verification tests, and opens a GitHub pull request.
7. **Resolution**: Upon successful re-testing and PR creation, the incident transitions to `RESOLVED` status with a permanent audit trail.

---

## 5. Security Posture & Isolation

- **Non-Root Container Execution**: Production Docker images run under an unprivileged `causecall` user (`UID 10001`) with runtime filesystem writes restricted to `/app/data`.
- **Credential Hygiene**: API tokens (Google Cloud, GitHub, Jira) are retrieved at runtime from environment variables or Google Secret Manager and are never baked into container layers or committed to source control.
- **Workspace Isolation**: The demo application runs in an isolated network sandbox (`transfers-demo-app`) with its own localized SQLite database, preventing contamination of host system data during diagnostic testing.
- **Redaction & PII Filtering**: Incoming telemetry and log payloads are scrubbed of sensitive authorization tokens, email addresses, and secret keys prior to LLM context ingestion.
