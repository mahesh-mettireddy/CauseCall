# 8–12-hour parallel build plan
Clock starts after docs and local workspace are available. Absolute submission deadline 6 Dec 2026 23:59 IST. Timeboxes are targets, not promises. Lead coordinator owns shared contracts, integration branch, lockfiles, cloud credentials and release decision. Limit to 3–4 concurrent coding agents (adjust for memory/quota). Separate worktrees based on a frozen baseline; no parallel edits to shared files. Use fast model for mechanical work, stronger reasoning for security/architecture, no token-heavy repetitive repo scans.

## Critical path and checkpoints
| Wall clock | Coordinator / workstreams | Gate |
|---|---|---|
| 0:00–0:45 | Preflight: source SHA/licence, clone, baseline, check Live SDK actual speech/function call, Enterprise app/admin/IAM, GitHub/Jira sandbox, GCP billing and region; create docs + common contracts commit. | Explicit PASS/BLOCKED matrix. If credentials missing continue local tasks and request consolidated operator inputs. |
| 0:45–3:15 | A sandbox/evidence, B workflow/security/store, C voice/UX, D QA/deploy scaffolding (if capacity). | Each branch build/test; real failure trace and contract stubs clearly test-only. |
| 3:15–5:00 | Lead integrates A then B; C binds actual endpoints; D runs baseline and deployed health-shell preflight if available. | Typed end-to-end actual incident; real native voice turn; no fake verdict. |
| 5:00–7:00 | B + A integration: external actions, fixed artifact retest; C actual interruption/approval and responsive UX; D security adversarial checks. | Same input fails/passes, real provider receipts, no stale approval. |
| 7:00–8:30 | Merge reviewed changes, local full tests, fresh Compose, human voice tests; publish independent GitHub repo after secret/licence checks. | Local release candidate with commit SHA, evidence and clean status. |
| 8:30–10:00 | Deploy sandbox and app to Cloud Run, Firestore, Secret Manager; register actual A2A in Gemini Enterprise; smoke from incognito and second network/device. | Deployed revision matches tested SHA, Enterprise invocation evidence. |
| 10:00–12:00 | Strict Goldfish review, fix blockers, repeat critical tests, record demo and submission materials. | No unresolved P0; deliver evidence-backed status and URLs. |

At 8h: if core is healthy, prioritize cloud and external tests. Cut P1 graph polish, memory UI, extra scenarios, optional Pipecat. If provider unavailable, document no-go rather than fake. Never burn all time on EGM loops; timebox findings and retest critical fixes. If 12h passes, report what remains and exact next action, not success.

## File ownership
| Workstream | Owns | Dependencies / deliverables |
|---|---|---|
| Lead | shared contracts, API router, package lock, Git/merge, README, cloud secrets, release | Commit interface freeze; no concurrent shared edits. Review every diff. |
| A: sandbox & evidence | transfers-demo-app/, engine/adapters/live_adapter.py (read-side only), sandbox client, evidence tests | Real bad/fixed artifact, structured runtime traces, isolated HTTP, version/runbook, failing/pass tests. Provide exact SHA and input. |
| B: workflow & security | causecall/workflow,state,store,action_service, tool_registry, integrations Git/Jira, policy/orchestrator targeted changes | CAS, scoped tools, actual MCP, shared investigation, proposal/edit/reject/execute/reconcile, Firestore/SQLite tests. Coordinate live_adapter changes via lead. |
| C: voice & frontend | causecall/voice_gateway.py, api/voice_live.py, ui/src/ | Live SDK actual roundtrip, typed event handling, three screens, responsive states, cancellation and approval UI. Consume frozen types. |
| D: QA & deployment | new tests not owned by A/B/C, scripts/preflight, deploy/smoke, .github/workflows, Docker/Compose proposals (lead approves) | Baseline, threat matrix, cloud health, test evidence, EGM fresh reviewers, submission package. |

## Tasks (dependency order)
T01 source copy, T02 baseline/lock, T03 provider preflight, T04 contract freeze; T05 sandbox bad/fixed + persistent logs, T06 evidence adapter; T07 durable store, T08 unified graph, T09 real MCP, T10 authorization ledger, T11 provider receipts; T12 native voice + barge-in, T13 UI + artifacts, T14 text/voice integration; T15 actual retest/closure; T16 test/regression/security, T17 public Git; T18 GCP deployment, T19 Enterprise registration, T20 deployed validation, T21 demo/submission. T05–T13 can run in independent streams after T04, with integrations gated by real upstream tests. T17 before final deployment per user; optional private cloud connectivity preflight only. Each task reports branch, commit, files, tests/exit codes, blockers and next dependency. Lead maintains TASKS.md/status table and integration commits. Never claim tasks done based solely on agent assertions.
