# System requirements (SRD)
All numerical values are initial acceptance targets, not measured facts. Report actual p50/p95 and environment; targets missed are documented and triaged, not hidden.

| ID | Requirement / target |
|---|---|
| S01 | Local repeatable build: Python 3.11 baseline (verify dependency support), Node version from compatible lockfile, Docker Compose, pinned dependency lock and source SHA; clean clone instructions; no secrets in repo. |
| S02 | Hosted demo: 1–5 simultaneous users, initial main service 1–2 GiB and sandbox 512 MiB–1 GiB; profile and adjust; no heavy local speech models in cloud. |
| S03 | Shell usable <2s warm on measured connection; initial request timeout bounded (e.g. 10s); status visible, retry/cancel; cold start measured independently; no infinite spinner. |
| S04 | Voice targets: first audible response <2s for simple turns, stop playback <500ms after detected barge-in under good network; investigation target <15s for canonical incident; acknowledge quickly and stream actual progress if slower. Use 3+ real trials per language/noise mode where time permits. |
| S05 | Evidence: all cited sources in defined test set valid and scoped; unverified conclusions abstain or show qualified status. |
| S06 | Unauthorized/stale/replayed/duplicate mutations: zero across adversarial test matrix. Never rely on LLM or frontend as authorization authority. |
| S07 | Durability: Firestore stores canonical state, operation records, event sequence; local SQLite transactional equivalent. No process-memory canonical approvals. No authoritative container-local files in hosted mode. |
| S08 | Reliability: WebSocket reconnect, recover persisted workflow state, cancellation/revision handling, explicit failures; read retries bounded; unknown write outcome reconciliation rather than blind retry. |
| S09 | Privacy: synthetic business data, text redaction on model egress and logs, no persisted raw audio; disclose raw native audio to provider before transcript redaction; prohibit sensitive audio. |
| S10 | Security: scoped identities, session/tenant checks, CSRF/origin controls, TLS, no public unrestricted writes, secrets server-side, path/URL/repo allowlists, request size and rate bounds. |
| S11 | Costs: target $5–15 initial eligible cloud usage (not quote); project-scoped billing alerts, max instances, time/token quotas and stop switch. Credit restricted to shortlisted Gemini project. |
| S12 | Accessibility: keyboard controls, focus management, live text transcript, status not color-only, WCAG AA contrast target, reduced-motion respect, mobile layout. |
| S13 | Observability: correlation IDs, redacted structured events, provider and model mode, request/voice timings, error code, operation receipts; distinguish observed/estimated. |
| S14 | Testability: existing reported 270 test baseline must be measured, new unit/contract/E2E/real voice/security/deployed checks; pin tested revision and produce machine-readable evidence. |
| S15 | Portability: same service interfaces for local and hosted; use explicit modes, no fixture fallbacks masquerading as live. |
| S16 | Integration access: Gemini Live and actual Gemini Enterprise registration/invocation checked; GitHub/Jira restricted credentials; MCP protocol handshake and real read tool call. |
| S17 | Code execution: only allowlisted reviewed sandbox revisions in isolated runtime with least privilege, bounded resources; no unsandboxed generated code or hot module reload in shared API process. |

## Degraded mode
UI remains usable when providers fail; live voice shows unavailable, text may use approved configured provider or deterministic abstention. External writes disabled on missing credentials; read-only guest demo may explore evidence. Never claim submission-ready when P0 provider features are blocked. A documented reduced demo is not equivalent to full proposal fulfillment.
