# CauseCall — Demo Script, Judge Quickstart & Build Journey

> Submission reference guide aligned with [docs/SUBMISSION.md](docs/SUBMISSION.md). Every claim reflects executed local behavior; unconfigured external/cloud capabilities remain explicitly marked `BLOCKED` until enabled.

---

## 1. 90–120 Second Demo Script (Live Product Only)

- **0–10s (Problem + Real Sandbox Failure):**
  > "CauseCall is a voice-native incident engineer — synthetic financial sandbox, real execution and governance."
  - Open CauseCall UI on **Sandbox** tab, confirm `early_morning_ist` (`00:30 IST / 19:00 UTC`, `₹45,000.00`, `same_day` standard tier), click **Execute Sandbox Transfer**.
  - Show real HTTP `400` failure (`CutoffExceededException`), generated `trace-TXN-SBX-...`, `bad` artifact runtime SHA, and click **Investigate Incident**.
- **10–35s (Bilingual Conversational Investigation & Grounded Citations):**
  - Speak (when Gemini Live is enabled) or ask in Hinglish/English: *"Bhai, 00:30 IST pe yeh same-day transfer kyun fail hua? Logs, cutoff.py, aur SOP check karo."*
  - Show LangGraph + `InvestigationManager` streaming tool events (`query_runtime_logs`, `inspect_git_commit`, `search_runbooks`), typed `EVIDENCE_CARD` citations pointing to exact `cutoff.py` UTC-vs-IST hour defect and SOP, plus explicit `VERIFIED` badge.
- **35–55s (Interrupt / Barge-In & Edit Invalidates Prior Proposal):**
  - Draft action proposal (`Action Preview` with canonical digest + challenge ID + read-back).
  - Trigger interruption / code-switch request (or click **Edit**) to adjust priority/assignee; highlight `PROPOSAL_INVALIDATED` on prior revision and generation of new challenge ID + canonical hash.
- **55–75s (Explicit Single-Use Approval + Verified Receipts):**
  - Confirm with exact challenge phrase (`Confirm CHG-...`); show `OPERATION_RESERVED`, external provider readback receipts (`BLOCKED_UNCONFIGURED` shown honestly locally when `GITHUB_TOKEN`/`JIRA_*` are absent; `VERIFIED_VIA_GET` shown when configured), and `sandbox_stage` switching the tenant sandbox scope to `fixed`.
- **75–100s (Mandatory Same-Input Regression & Closure):**
  - Run **Verify & Close Incident** on identical business input (`₹45,000.00`, `same_day`, `early_morning_ist`) with a fresh idempotency key; show before (`bad` fails `400`) vs after (`fixed` succeeds `200`), real pytest pass summary, and `RESOLVED` transition + SHA-256 `Audit Ledger` proof.
- **100–115s (Measurements, Honest Limitations & Repository Link):**
  - Show local latency benchmarks (`evidence/perf-samples.json`, explicitly labeled synthetic local sample), A2A AgentCard (`/.well-known/agent.json`), and state clearly which cloud/Enterprise/live-voice steps require configured billing & credentials.

---

## 2. Judge Quickstart

1. Open the deployed or local CauseCall URL in a fresh incognito browser window (`http://127.0.0.1:8080` locally).
2. Shell loads immediately without blocking spinners; top bar displays `Reviewer` (or `Guest Read-Only` if server `CAUSECALL_REVIEWER_ACCESS_CODE` is set — click **Reviewer / Session** and enter the provided access code to unlock mutations, or stay in read-only exploration mode).
3. Switch to **Sandbox** -> Run `early_morning_ist` (`00:30 IST`) -> Click **Investigate Incident** -> Ask in **Workspace** why it failed.
4. Click **Draft Action Proposal**, test **Edit** (or voice barge-in) to confirm stale challenge invalidation, then click **Approve** and verify with **Verify & Close Incident**.
5. Click **Audit Ledger** to verify the tamper-evident SHA-256 hash chain, or **Export Handover** for a PII-redacted incident report.
6. **Troubleshooting**:
   - **Voice shows `Degraded / Unavailable`**: Native Gemini Live audio requires `GEMINI_API_KEY` or billing-enabled Vertex AI credentials; use the text turn composer cleanly without guessing unverified voice pass.
   - **Action effects show `FAILED` / `BLOCKED_UNCONFIGURED`**: Live GitHub/Jira writes require `GITHUB_TOKEN` + `JIRA_*`; use `stage_fixed_artifact` for full local regression + closure when external tokens are intentionally omitted.

---

## 3. Build Journey & Presentation (PDF Outline)

1. **Prior Feedback & Why Dashboard Prototypes Fail:** Lessons from Ticket 74049 (static dashboard/loading screen) and Dec 4 feedback (live triage, noisy bilingual interruption, pinned Git/Jira receipts, measured timing).
2. **CauseCall End-to-End Lifecycle:** Failure -> Trace -> Grounded Verification -> Read-Back + Challenge Approval -> Per-Effect Reconciliation -> Before/After Fixed Regression -> Closure.
3. **Architecture & Source Reuse vs. New Engineering:** Evolution from `TriagePilot` (`engine/orchestrator.py`, `verifier.py`, `trust.py`, `pii_guard.py`, `live_connectors.py`) into unified `causecall/` + isolated `transfers-demo-app/`.
4. **Protocol & AI Integration (LangGraph, MCP, A2A, Gemini Live):** Shared investigation controller, `/mcp` Streamable HTTP read+propose server, read-only A2A AgentCard (`/.well-known/agent.json`), bidirectional AudioWorklet + turn-generation barge-in gateway.
5. **Real Synthetic Evidence & Before/After Proof:** Deterministic `bad` (`utc >= 16`) vs `fixed` (`Asia/Kolkata`) transaction & fee `Decimal` precision verification.
6. **Governance, Human Approval, PII & Security Hardening:** Canonical JSON hash + single-use challenge + edit invalidation + CAS operation locking + two independent Elephant–Goldfish security audits & remediations.
7. **Measured Latency & Honest Verification Ledger:** Observed `pytest` counts, `smoke_e2e.py`, responsive Playwright QA (`1440x900`, `768x1024`, `360x800`), local synthetic latency samples (`N=5`), and honest `BLOCKED` cloud ledger.
8. **Cloud Run Architecture, Cost Guardrails & Next Steps:** Private IAM `causecall-sandbox`, public-shell `causecall` (`max-instances=2`, Firestore `@firestore.transactional`), Secret Manager bindings, `$5/$10/$15` budget targets, and Enterprise A2A roadmap.
