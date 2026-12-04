# CauseCall | Engineering handoff
**Version:** 1.0 • 2026-12-05 • Team LeoForge • Status: design baseline, not implemented or certified

**Every incident has a cause. Just ask.** CauseCall is the evolution of the shortlisted TriagePilot Voice proposal: a voice-native, evidence-first enterprise incident engineer. Build a real closed loop, not a replay dashboard. Deadline from organizer reminder: **6 December 2026, 23:59 IST**. Target 8–12 hours of implementation using AI assistance; credentials and provider approvals may extend it. Scope is 1–5 concurrent prototype users, synthetic data only, not production banking.

## Start here
1. Download the whole `docs/` folder into a local, new `causecall` workspace. Do not modify the original TriagePilot repo.
2. Read this file, `prompt.md`, `REQUIREMENTS_TRACEABILITY.md`, `REJECTION_REGRESSION.md` and `ARCHITECTURE.md` first. Give `prompt.md` to Antigravity in the local workspace. The operator must configure provider access; never paste secrets into the agent conversation.
3. Use the parallel plan in `BUILD_PLAN.md` and `ANTIGRAVITY.md`. Commit a baseline and separate worktrees; integrate only tested changes. Build locally, then push the independent GitHub repository, then deploy and test on GCP.
4. Treat all test targets as **unmeasured** until evidence exists. Do not submit a replay as a live incident or mark a blocked integration complete. A no-go is an acceptable honest outcome; document gaps.

## Document map
| File | Purpose |
|---|---|
| PRD.md | Product goals, personas, positioning, scope |
| FRD.md | Functional requirements, acceptance IDs |
| SRD.md | System requirements, security and reliability targets |
| TRD.md | Implementation contracts, dependencies, directory plan |
| ARCHITECTURE.md | Architecture and rationale, ADRs, state ownership |
| UI_UX.md | Design system, wireframes, states, accessibility |
| SOURCE_REUSE.md | Exact pinned source and reuse/repair manifest |
| AGENT_HARNESS.md | Context, graph, voice, MCP, tools, approval protocol |
| API_DATA_CONTRACTS.md | Endpoint/event schemas, persistence and errors |
| SECURITY.md | Threat model, controls and public demo boundary |
| BUILD_PLAN.md | 8–12h critical path, workstream ownership and gates |
| ANTIGRAVITY.md | IDE/CLI parallel worktree execution instructions |
| EVALUATION.md | Test matrix, performance methodology, evidence |
| REJECTION_REGRESSION.md | Organizer feedback and hard release tests |
| ELEPHANT_GOLDFISH.md | Adversarial design review and runtime review protocol |
| DEPLOYMENT.md | Local, Git, Cloud Run, Enterprise, cost and rollback |
| REQUIREMENTS_TRACEABILITY.md | Proposal/feedback-to-code/test mapping |
| SUBMISSION.md | Judge journey, demo, build journey and deliverables |
| SOURCES.md | Provenance, authoritative references and unknowns |
| prompt.md | Single autonomous builder prompt |

## Precedence
User-approved constraints and organizer rules > traceability and rejection gates > FRD/SRD > architecture/security/contracts > task plan/UI. If conflict, choose safer minimal implementation and record ADR, impact and deferred commitments; never silently downgrade a P0. `prompt.md` directs execution, not overrides. Verify source URLs/versions before use. Never spend unrelated hackathon credits or submit employer/client IP.
