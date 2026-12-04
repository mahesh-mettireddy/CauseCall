# Functional requirements (FRD)
Priority P0 is release-critical; P1 is secondary (some originally proposed features still require explicit disclosure if omitted). Each ID maps to EVALUATION.md.

| ID | Requirement | Acceptance / failure behavior |
|---|---|---|
| F01 P0 | Sandbox transaction execution | Actual HTTP transaction against isolated defect service, generated trace/ledger/logs linked by ID; no precomputed verdict. User can change inputs and obtain different real outcomes. |
| F02 P0 | Detect/manage incident | Failure creates scoped incident with timestamps, source revision, status; list/open/assign incidents, dedup repeat failures by trace or signature without conflating sessions. |
| F03 P0 | Unified conversation | Typed and native voice requests use the same investigation service; selected resource is server-validated context. Free-form questions may abstain; no model-only verified report. |
| F04 P0 | Evidence | Query bounded runtime logs, transaction record, exact deployed commit and runbook; cite ID/path/line/sha/timestamp. Verify evidence exists; mark missing/stale/conflicting. |
| F05 P0 | Investigation | Existing specialists + deterministic trust/reconcile/verifier. User can steer, provide new evidence and invalidate older conclusions; no unsupported verified cause. |
| F06 P0 | Native live voice | Bidirectional Gemini Live audio, microphone permission handling, live transcript where supported, mute/stop, text fallback; human test EN/HI/TE, Hinglish/Tenglish. No simulated success. |
| F07 P0 | Barge-in | Interrupt playback, discard queued old audio, cancel stale read operation or ignore late result by turn revision; preserve committed state. Correction invalidates prior approval and requires new read-back. |
| F08 P0 | Action proposal/read-back | Exact incident, severity, assignee, target project/repo, action diff and side effects displayed and read aloud from canonical payload; allow edit/reject. Server challenge bound to user/session/revision, expiry and one-time token. |
| F09 P0 | External mutations | Approved GitHub issue, Jira ticket/assignment and restricted remediation PR; verify each via GET and store provider ID/URL/status. Failure cannot be renamed as success; partial success persisted separately. |
| F10 P0 | Remediation | Select known reviewed fixed revision or vetted allowlisted patch, create actual PR, run isolated regression and deploy/select exact fixed sandbox artifact only with approval. No arbitrary shell or production merge. |
| F11 P0 | Verification and closure | Same business input (fresh idempotency key where required) fails before, passes after; record runtime SHA/image, tests, trace, actual ledger result. Close only if all required proof and policy checks pass; otherwise remain unresolved. |
| F12 P0 | Persistence | Conversations (redacted summaries), incident, evidence, action, receipts and state survive restart. Recover from safe node; pending external effects reconciled. |
| F13 P0 | Integration | Real MCP protocol calls for evidence tools; one approved executor; A2A agent registered and invoked via Gemini Enterprise. If unavailable, expose honest blocked status. |
| F14 P0 | Metrics and audit | Capture ordered timestamped lifecycle, per-tool timing, approval wait, model usage when provider supplies, audit digest and outcome. No guessed token/cost values labeled actual. |
| F15 P0 | Accessible UX | Responsive three-view workspace, immediate shell, finite loading and accessible retry/reconnect; public demo opens with safe scoped authorization. |
| F16 P1 | Knowledge/memory | Index English runbooks and verified incident summaries; cross-language query via model/retrieval; Chroma rebuildable cache if time permits. Filter tenant and revision, never use old conclusion as proof. |
| F17 P1 | Generative artifacts | Trusted UI catalogue renders typed evidence/diff/lifecycle cards, selected context and causal links from verified relationships; no arbitrary HTML. |
| F18 P1 | Handover | Export concise redacted summary, evidence, actions and open work, accurately distinguishing proposed from confirmed. |

## Incident states
DETECTED → INVESTIGATING → NEEDS_EVIDENCE or ROOT_CAUSE_VERIFIED → ACTION_PROPOSED → AWAITING_APPROVAL → EXECUTING → REMEDIATION_STAGED → VERIFYING → RESOLVED. Failure/partial/unknown stays actionable; rejected/expired/stale proposals do not mutate. A new contradictory evidence revision returns to investigation. Never convert “PR opened” to “resolved.”

## MVP incident
Use real `transfers-demo-app` logic and a deterministic injected clock. Choose a boundary case where defective and fixed revision produce opposite outcomes, verified by tests before demo. If existing cutoff code does not reproduce reliably, select the fee calculation defect and record reason; do not hardcode logs, diagnosis or test result. No real financial operations. Additional scenarios (fees, idempotency) only after one complete P0 loop.
