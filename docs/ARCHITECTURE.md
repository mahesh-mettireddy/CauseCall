# Architecture baseline and decisions
## Design
One FastAPI modular monolith (React static assets, WebSocket, SSE, MCP mount, A2A adapter, orchestration) plus one separately isolated transfers sandbox service. External dependencies: Gemini Live/text, Gemini Enterprise registration, Firestore, GitHub, Jira. Local Compose maps the same interfaces to SQLite and sandbox; Chroma is an optional rebuildable read cache. No Redis, Kafka, Kubernetes, GPU, compulsory Pi/Pipecat, custom vector DB service, or new swarm.

```mermaid
flowchart TD
 U[React workspace: voice / chat / evidence] --> G[FastAPI gateway + auth]
 G <--> V[Gemini Live adapter]
 G --> L[LangGraph conversation controller]
 V --> L
 E[Gemini Enterprise A2A] --> G
 L --> I[Imported TriagePilot investigation service]
 I --> A[Existing ADK specialists / verifier / trust]
 A --> M[Scoped MCP tool registry + adapters]
 L --> P[Deterministic approval and execution service]
 P --> X[GitHub and Jira restricted workspaces]
 M --> S[Isolated transfer sandbox]
 P --> S
 M --> K[Runbooks and exact Git revision]
 L --> D[(Firestore / local SQLite)]
 P --> D
 I --> D
 G --> D
```

## Boundaries and ownership
- Gateway verifies identity, origin, tenant, quotas; text/voice/A2A adapters use identical domain service. A2A vended tools default read-only. MCP mount uses actual protocol; both internal and protocol dispatch call same scoped Python functions. No duplicate business logic or network loopback just for architecture theatre.
- LangGraph owns dialogue/workflow transitions; use a small explicit graph with bounded loops. Existing `InvestigationManager` owns investigation execution only; normalize its report and evidence into canonical incident state. Keep separate immutable investigation artifacts, not duplicate authoritative incident status. Existing ADK swarm is subordinate, not another conversation orchestrator.
- Firestore is hosted authority. SQLite local adapter uses same transaction invariants. Persist workflow boundaries and monotonic event sequence; resume safe nodes from durable state, not untested custom checkpoint claims. Chroma indexes derived redacted content only, scoped and rebuildable; fall back to bounded lexical retrieval explicitly.
- External operation service owns state-changing effects, authorization and reconciliation. No model directly calls mutating provider APIs. Sandbox has no credentials to write GitHub/Jira; fixed artifacts reviewed and scoped. Do not import/reload user-edited Python in main server. Separate sandbox runtime with controlled version selection, no user-supplied code.
- Gemini Live native audio is streamed server-side through SDK; model IDs configurable and smoke-tested. Audio generation is not the authority for action payload. Use canonical deterministic read-back text (audio via provider with verification or deterministic TTS); approval must refer to current challenge. Stop playback on interruption. Voice fallback is explicitly labeled.

## ADR register
| ADR | Selected | Rejected alternative / reason |
|---|---|---|
| 01 | Modular monolith + sandbox | Microservices add deployment/IPC risk; sandbox isolation is necessary. |
| 02 | Pinned reuse | Rewrite loses regression evidence and time. |
| 03 | Thin LangGraph + existing ADK | Two competing planners/state graphs increase drift and latency. |
| 04 | Official Live SDK, optional Pipecat starter | Mandatory Pipecat adds uncertainty; use if 30-minute spike proves faster, otherwise direct SDK. |
| 05 | Mounted MCP, shared adapters | Separate tool server fleet not needed for 1–5 users; still prove protocol call. |
| 06 | Firestore hosted / SQLite local | Existing Firestore reduces rework, avoids Cloud SQL idle cost; documented deviation from deck. |
| 07 | Reviewed bad/fixed artifacts | Arbitrary generated patches and hot reload are unsafe. Real PR plus actual retest, disclose known fix. |
| 08 | Trusted typed UI catalogue | Arbitrary generated HTML/security risks and heavier UI. |
| 09 | Persistent operation ledger | Hash alone cannot stop duplicate or uncertain external writes. |
| 10 | One scenario first | Three half-working demos risk repeating rejection. |
| 11 | Gemini Enterprise preflight | Native Live/A2A endpoint alone does not prove Enterprise integration. |
| 12 | Scoped reviewer access | Public unrestricted write endpoint exposes credentials and cost; public shell + scoped demo session/access code as appropriate. |
| 13 | Explicit degraded mode | Silent fixture/local write fallback misleads judges; no verified live badge for replay. |
| 14 | Chroma derived cache P1 | Not required for core investigation; document gap if proposal cache absent. |

## Lifecycle
Transaction → actual runtime error and trace → incident → read tools → deterministic verification → proposal → human read-back/confirmation → operation reservation → real external effects → receipt readback → fixed sandbox regression → closed incident only with verified result. Reopen on new evidence. Network failures and model timeouts yield partial/unknown, never successful closure.

## Implementation feasibility
8–12h assumes existing baseline builds, provider access and parallel independent work. No estimate is a promise. Design has conditional GO only; provider access, baseline, external write safety, genuine remediation and cloud judge test remain gates. See [docs/ELEPHANT_GOLDFISH.md](docs/ELEPHANT_GOLDFISH.md).
