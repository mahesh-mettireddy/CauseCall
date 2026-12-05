# Requirements traceability and proposal coverage
Source: submitted 12-page TriagePilot Voice deck (pages 2–11), Dec 4 feedback and Nov 11 rejection. Statuses strictly follow [docs/EVALUATION.md](docs/EVALUATION.md): only directly executed behavior is marked `PASS`; unconfigured cloud/provider/Enterprise gates remain explicitly `BLOCKED`.

| Source commitment | Design / requirement | Proof / gate | Status | Implementation & Evidence |
|---|---|---|---|---|
| p2–4 native audio-to-audio, multilingual | Live SDK, F06/S04 | T05 | PARTIAL / BLOCKED (Live API) | Gateway/WebSocket/AudioWorklet implemented (`causecall/voice_gateway.py`, `api/voice_live.py`, `ui/public/pcm-worklet.js`, `tests/test_voice_stream_c.py` `7 passed`); real Gemini Live session & noisy mixed-language audio UAT `BLOCKED` pending `GEMINI_API_KEY` or billing-enabled Vertex AI project. |
| p2–5 barge-in / code switch | turn revision, F07 | T06 | PASS (Unit/Fake Live) / BLOCKED (Live Audio) | Turn-generation barge-in cancellation & state recovery tested in `tests/test_voice_stream_c.py`; real acoustic interruption UAT awaits live Gemini Live key. |
| p3–5 cross-language evidence and runbooks | F03–F05/F16, existing tools | T03/T04/T16 | PASS | `causecall/workflow.py`, `causecall/knowledge.py`, `engine/orchestrator.py` grounded SOP/file/log retrieval (`eval/tests` + `tests/test_workflow_stream_b.py`). |
| p3–4 proof exact Git SHA/log trace | F04–F05 | T02/T03/T04 | PASS | Sandbox `GET /api/revision` + `POST /api/sandbox/transactions` + `/api/logs` return runtime SHA & trace IDs (`tests/test_sandbox_stream_a.py`, `evidence/smoke-e2e-local.json`). |
| p3–5 action-oriented incident lifecycle | F01/F02/F09/F11 | T02/T09/T10 | PASS (Local) | End-to-end failure -> incident -> LangGraph turn -> proposal -> single-use approval -> staged fix -> same-input regression verified (`tests/test_workflow_stream_b.py`, `evidence/smoke-e2e-local.json`). |
| p4–5 spoken read-back hash gate | F08, S06 | T06/T07/T08 | PASS | Canonical JSON digest, challenge ID, CAS revision check, edit-invalidates-proposal, single-use approve, and speech read-back gate (`causecall/action_service.py`, `causecall/voice_gateway.py`, `tests/test_security_release_d.py`). |
| p4–5 real GitHub/Jira writes and rollback PR | F09/F10 | T09/T10 | PASS (Mocked GET) / BLOCKED (Live Remote) | `causecall/integrations/providers.py` implements GitHub issue/PR & Jira REST creation + marker GET reconciliation without fake local fallback; real external mutations `BLOCKED` awaiting `GITHUB_TOKEN` & `JIRA_*`. |
| p4 acoustic resilience | F06/S04 | T05 noisy conditions | BLOCKED | Awaits real human noisy-room microphone UAT once Gemini Live key/billing is active. |
| p4–9 Presidio / audit | S09/F14 | T14/T18; disclose raw audio | PASS | Regex + lazy Presidio `PIIGuard` (`engine/pii_guard.py`) + SHA-256 hash-chained audit ledger (`causecall/store.py`) + explicit UI/WS unredacted audio disclosure (`ui/src/components/VoiceLiveBar.tsx`). |
| p6 wireframe | UI_UX, F15/F17 | T20/T23 | PASS (Local Browser) / BLOCKED (Deployed Incognito) | Three-view UI (`WorkspaceScreen`, `IncidentsScreen`, `SandboxScreen`) verified at `1440x900`, `768x1024`, `360x800` in `evidence/screenshots/browser-qa-report.json`. |
| p7–9 LangGraph | thin controller F03/F12 | T03/T11 | PASS | Thin LangGraph state graph orchestrating `InvestigationManager` in `causecall/workflow.py` (`tests/test_workflow_stream_b.py`). |
| p7–9 MCP parallel retrieval | F13 + reused ADK | T12/T03 | PASS | Streamable HTTP `MCPServer` mounted at `/mcp` exposing 9 scoped tools (`causecall/tool_registry.py`, `evidence/smoke-e2e-local.json`). |
| p7–9 Chroma cache | F16 P1, scoped rebuildable cache | T16; if absent disclose | PASS (Lexical Fallback Disclosed) | `causecall/knowledge.py` uses Chroma when installed (`requirements-optional.txt`) and explicitly reports `"knowledge_backend": "lexical"` when absent. |
| p7–9 FastAPI Cloud Run | S02/S03 | T15/T19 | PASS (Local) / BLOCKED (Cloud Run) | Multi-stage `Dockerfile`, `docker-compose.yml`, `scripts/deploy_gcp.{ps1,sh}`, `/healthz`, `/readyz`; live Cloud Run deploy `BLOCKED` pending `gcloud` CLI & GCP billing. |
| p7–10 Cloud SQL/SQLite audit | Firestore hosted + SQLite local (ADR06) | T11/T14; explicit deviation | PASS (SQLite) / BLOCKED (Live Firestore) | Explicit ADR-06 deviation implemented in `causecall/store.py` (`@firestore.transactional` CAS + SQLite WAL); live Firestore unexecuted due to GCP billing block. |
| p9 Gemini Enterprise connectors | F13 actual A2A registration/invocation | T13; disclose actual path | BLOCKED | A2A `/.well-known/agent.json` & JSON-RPC handler verified locally (`eval/tests/test_live_adk_a2a.py`, `evidence/smoke-e2e-local.json`); Gemini Enterprise portal registration `BLOCKED`. |
| p10 cost and credit | S11 | T22 actual eligible usage | BLOCKED | Budget alerts (`$5/$10/$15`) & low-cost instance bounds documented in `scripts/deploy_gcp.*`; actual spend/credits `0` because GCP billing is inactive. |
| p11 business impact / 40–60% faster | PRD, measured comparison | T14; estimates not claimed as measured | PASS (Synthetic Local Sample Only) | `evidence/perf-samples.json` explicitly scoped as local synthetic latency (`N=5`), not production MTTR population or ROI claim. |
| Nov 11 dashboard, simulated, stuck loading | R1–R3 | T23, T02/T10/T15 | PASS (Local) / BLOCKED (Public URL) | Immediate UI shell (`406–672ms` load), real HTTP sandbox transactions, real SSE & canonical actions verified locally (`evidence/smoke-e2e-local.json`, `browser-qa-report.json`); public incognito awaiting T18. |
| Dec 4 noisy mixed speech, pinned Git/Jira, MTTR | R4–R6 | T05/T06/T09/T14 | PARTIAL / BLOCKED | Local governance & synthetic perf verified; live speech, remote Git/Jira writes & public deployment `BLOCKED` pending operator credentials/billing. |

## Release evidence convention
- Full test suite: see `evidence/test-results.json`
- Local live smoke: [evidence/smoke-e2e-local.json](evidence/smoke-e2e-local.json) (`14/14 PASS`)
- Responsive Playwright QA: [evidence/screenshots/browser-qa-report.json](evidence/screenshots/browser-qa-report.json) (`PASS` at `1440x900`, `768x1024`, `360x800`)
- Synthetic latency sample: [evidence/perf-samples.json](evidence/perf-samples.json)
- Secret & license scan: `scripts/secret_license_scan.py` (`PASS`, `0` findings)
- Environment preflight: [evidence/preflight-status.json](evidence/preflight-status.json)
- Independent Goldfish review & verdict: [evidence/EGM_REVIEW.md](evidence/EGM_REVIEW.md), [evidence/RELEASE_VERDICT.md](evidence/RELEASE_VERDICT.md)
