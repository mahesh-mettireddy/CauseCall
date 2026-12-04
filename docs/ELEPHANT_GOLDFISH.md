# Elephant–Goldfish design review and independent judge protocol
## Method and status
Official EGM: https://github.com/google/elephant-goldfish-model ; https://github.com/google/elephant-goldfish-model/blob/main/docs/getting_started.md ; https://github.com/google/elephant-goldfish-model/blob/main/docs/designs/review.md . Elephant holds project context; Goldfish receives deliberately restricted fresh context and reviews evidence, not the builder's confidence. This document is an **EGM-inspired desk critique by the document author**, not execution of the official plugin or independent subagent review. It makes concrete design corrections. The builder must run independent fresh-context reviews using official plugin when available, or explicitly labeled manual clean sessions. No fabricated reviewer outputs.

## Elephant proposal
Reuse pinned TriagePilot core, use thin LangGraph conversational state, existing ADK specialists, mounted MCP, official Live SDK and isolated executable transfer sandbox, Firestore for durable state and bounded cloud infrastructure. One excellent incident, actual GitHub/Jira and retest, progressive disclosure UI. Why best: retains validated engineering while focusing on previous rejection and published proposal. Alternative microservices/custom voice/rewrite adds deployment risk; simpler single prompt or replay fails product goal. 8–12h conditional on preflight and reuse.

## Goldfish-style adversarial review (senior developer / rejecting judge)
Assume rejection until evidence proves otherwise. Severity C=critical, H=high, M=medium. These are design findings, not verified runtime fixes.

| Finding | Severity | Why reject | Design disposition / remaining proof |
|---|---|---|---|
| G01 Existing chat asks LLM for verdict without verifier | C | Unsupported claims look verified | Route all modalities to shared engine; T03/T04 required. |
| G02 Existing live adapter reloads target modules inside main process; canned data | C | Unsafe and not independent runtime evidence | Separate HTTP sandbox, actual logs/revisions, T02/T10. |
| G03 Local issue fallback looks like successful external write | C | No evidence of Jira/Git mutation | Distinct local/remote status, actual GET receipt, T09. |
| G04 Existing edits may rehash during approval | C | User didn't confirm final payload | New challenge/revision required; T06/T07. |
| G05 Hash alone does not enforce exactly-once | C | Race and timeout duplicate writes | Atomic reservation and per-effect marker; external calls outside transaction, reconcile unknown; T08/T11. No blanket exactly-once claim. |
| G06 PR opened is not resolution | C | No demonstrated remediation | Exact fixed artifact, same input retest, closure gate T10/T21. |
| G07 Public demo exposes costly or mutating endpoints | C | Abuse and cross-tenant risk | Scoped reviewer auth/quotas; disable legacy admin; T17/T22. |
| G08 Loading screen blocks judge | C | Repeats prior rejection | Immediate UI shell, bounded error/retry, deployed blind reviewer T15/T23. |
| G09 Live API does not prove Enterprise | H | Missing core judging criterion | Preflight Enterprise app/admin and actual registered invocation T13; blocker if absent. |
| G10 Audio redaction cannot precede native streaming | H | Privacy overclaim | Synthetic-only consent, no raw audio storage, redacted text, T18; disclose residual. |
| G11 Three orchestrators / extra voice dependencies | H | Complexity and latency | Thin LangGraph, existing ADK subordinate, Pi/Pipecat optional; T03. |
| G12 Container-local persistence / memory | H | Restart loses incident and approval | Firestore authority/SQLite local; T11. |
| G13 Two services and PR/fixed artifact timing | H | 12h likely slips if integrations blocked | Preflight all providers, known reviewed bad/fixed revisions, one scenario, parallel worktrees. T09/T10. |
| G14 Voice interruption after effect committed | H | UI may suggest rollback or stale authorization | Clear playback/cancel read only; preserve receipt, new action if compensation requested. T06/T08. |
| G15 Metrics based on estimates or narrow fixtures | H | No measured impact | Real human tests, raw times/manual baseline, T05/T14. |
| G16 Cache may leak stale tenant context | H | Wrong evidence or cross-scope exposure | Scoped rebuildable cache; prior resolution revalidated, T16/T17. |
| G17 Budget alerts not hard cap | M | Overspend | Max instances/quotas and stop switch, inspect eligible spend cap; T22. |
| G18 UI scope excessive | M | Polish sacrifices workflow | Three screens, typed reusable artifacts, defer graph/extra scenario. T20/T23. |
| G19 Original deck Cloud SQL/SQLite, new Firestore | M | Unexplained proposal drift | Document ADR; preserve functional persistence, explain rationale. |
| G20 Reuse and licensing | H | Eligibility/IP risk | Pin source, preserve MIT/third-party attribution, disclose prior work, synthetic data. |

## Design verdict
CONDITIONAL GO for implementation only. The architecture fixes the *design* direction of every critical issue; none are accepted as runtime-fixed until tests pass. It is not a winning guarantee. Goldfish rejects a release with any open C/H or unmet P0. Existing source code reported benchmarks do not count as new runtime evidence. Time feasibility conditional, not certified.

## Actual independent review instructions
1. Lead/Elephant freezes docs/contract and writes compact review packet with source SHA, requirement IDs, architecture and diff, evidence locations; no builder self-praise or conclusions. Spawn separate fresh-context Goldfish agents (official EGM if supported; confirm fresh-context isolation) with read-only access. One architecture/security senior reviewer, one strict product judge, one runtime/deployment reviewer. Do not share other reviewers' conclusions before independent pass.
2. Prompt each: “Assume I am deciding whether to reject CauseCall. You are a strict senior developer and hackathon judge. Inspect actual files/test evidence or use the live app. Cite path:line/test ID/receipt. Identify exploit, fake workflow, unmet proposal, unusable UI, instability, unsupported claim and time risk. Grade severity and reproducibility. No benefit of doubt. Return REJECT / CONDITIONAL / PASS and concrete fixes; missing evidence is BLOCKED, not PASS.”
3. Elephant adjudicates each finding, fixes valid issues with test, documents disagreement and evidence. Repeat fresh-context review on changed scope. Stop at timebox or no C/H; if unresolved, explicit NO-GO. Do not equate same-context roleplay with independent review. Preserve findings and review provenance in `evidence/EGM_REVIEW.md` including reviewer mode, files inspected, tests, dates and open issues.
4. Final Goldfish judge uses public URL in incognito; execute incident unaided, voice interruption, approval, external receipts and actual retest. Record failures and screenshots. Release only with P0 evidence and operator signoff.
