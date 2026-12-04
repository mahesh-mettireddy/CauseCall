# Source reuse manifest
Source inspected: https://github.com/mahesh-mettireddy/TriagePilot/tree/6b01dab3d7536d4fe1a85688fcd3de67611b326e (28 Nov 2026). MIT per repository README; verify LICENSE and preserve attribution. The repo reports 270 tests, not independently run here. Verify checkout SHA and actual tests; record baseline failures before edits.

| Path | Action / rationale |
|---|---|
| engine/agents/specialists.py, hypothesis_agent.py, report_agent.py | Preserve specialist/reasoning behavior, integrate reports into workflow. |
| engine/verifier.py, reconcile.py, trust.py, next_check.py, planner.py, tool_budget.py, schemas.py | Copy unchanged first; extend schemas via additive wrappers; protect deterministic verification. |
| engine/adk_orchestration.py, adk_tools.py | Preserve parallel evidence engine; expose tools through shared registry/MCP. |
| engine/pi_harness.py, ai_runtime.py | Retain optional harness and configurable provider; no compulsory sidecar. |
| engine/policy.py, orchestrator.py | Preserve report policy/trust, repair approval lifecycle. Existing operator edits can rebind hash within approval; require new confirmation. Persist supersession. No direct fixture WritePort in live workflow. |
| engine/pii_guard.py, masking.py, leakcheck.py, audit.py, observability.py, telemetry.py | Reuse and add tests for new egress paths; Presidio currently optional English NLP, not guaranteed multilingual. Audit hash tamper-evident, not tamper-proof. |
| engine/ports/, adapters/fixture_adapter.py | Retain interfaces and fixtures for tests only. |
| engine/adapters/live_adapter.py | Adapt; existing `execute_live_demo_transaction` reloads modules and emits synthetic-domain telemetry inside main process. Replace live path with sandbox HTTP and actual service logs. Existing `LiveWriteAdapter.create_issue` falls back to local ledger; remove from live success path. Add actual Jira and PR endpoints. |
| engine/persistence.py | Existing Firestore reports/events; memory default. Extend canonical incidents, approvals, operations, durable supersession. SQLite local. |
| api/chat.py | Repair: observed path asks model for JSON verdict, defaults trust to 0.5 and estimates token count; does not consistently invoke deterministic pipeline. Route through shared service; no default verified verdict. |
| api/main.py, api/sse.py, api/ratelimit.py, api/metrics.py, api/ingest.py, api/connectors.py | Reuse route patterns and controls; audit public endpoints, reset/edit routes, size limit including streamed body, auth. |
| api/a2a.py | Existing AgentCard and JSON-RPC endpoints. Validate current protocol and actual registration/invocation; default read-only. |
| api/voice.py, engine/voice.py | Optional legacy STT/TTS fallback, label accurately; native Live path new. |
| transfers-demo-app/app/ | Existing actual FastAPI endpoints, transfer/fee/limit logic. Current in-memory ledger, default current_daily_total=0, simulated bank behavior. Add persistent synthetic ledger, injected clock, real structured runtime logs, reviewed bad/fixed artifacts. No real funds. |
| data/clientrepo/, data/*.bundle, data/history/ | Keep pinned test sources; do not claim deployed revision unless runtime attestation matches. |
| data/bundles/, data/replays/, data/fixtures/ | Regression/test only; runbook content can be migrated into genuine versioned sandbox docs, not canned root-cause answers. |
| ui/src/components/EvidenceCardItem.tsx, ProofModal.tsx, TimelineStream.tsx, TrustMeter.tsx, AuditDrawer.tsx, VoiceModeBar.tsx | Selectively retain styles and logic; update contracts, accessible status. |
| ui/src/screens/ChatCockpit.tsx, CockpitScreen.tsx, App.tsx | Adapt into 3-view workspace; remove dashboard default. Eval/Architecture screens optional dev tools, not landing. |
| eval/, evals/, scripts/run_eval.py, existing tests | Copy all; regression baseline and new tests. Preserve assertions or document justified intentional changed behavior; no deleting failures. |
| Dockerfile, docker-compose.yml, scripts/deploy_cloudrun.* | Adapt existing deploy patterns; remove unverified `earendil/pi:latest` from default profile. Verify each command. |

## Reuse procedure
`git clone https://github.com/mahesh-mettireddy/TriagePilot.git <temporary-source>`; checkout exact SHA detached; inspect tracked files and licence. Copy source excluding `.git`, credentials, local logs/cache/model artifacts into a NEW causecall repository while preserving docs. Record source commit, file hashes for preserved core, changes and licence notices. Never push to original remote. Test before changing. Preserve source lineage in README, document existing versus new functionality and no employer/client IP. Public disclosure only after secret/licence scan.
