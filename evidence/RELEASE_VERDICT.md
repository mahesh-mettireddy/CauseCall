# CauseCall Release Verdict

- **Branch / Candidate**: `feat/causecall-release` targeting `https://github.com/mahesh-mettireddy/CauseCall` (`main`)
- **Date**: 2026-12-05
- **Local Implementation, Security & E2E Gates**: **PASS** (`0` paid model API calls)
- **Bounded Live Vertex AI Evaluation (`gemini-4-hydrogen` / `gemini-4-argon`)**: **PASS** (preserved from `evidence/live-vertex-eval.json`)
- **Docker Local Container Smoke**: **BLOCKED** (Docker Desktop daemon stopped locally; `docker compose config --quiet` passed)
- **Cloud Run Deployment**: **NOT_DEPLOYED** (intentionally withheld per operator boundary until PR review)
- **Human Microphone Voice UAT**: **PENDING_MANUAL** (`docs/MANUAL_VOICE_EVALUATION.md`)
- **Overall Release Determination**: **CONDITIONAL GO (Ready for GitHub PR & Pre-Deploy Review)**

---

## 1. Executed Evidence (Observed Final Validation)

| Gate | Command / Script | Result | Exact Metrics / Scope | Evidence Artifact |
|---|---|---|---|---|
| Root Test Suite | `.\.venv\Scripts\python.exe -m pytest -q --import-mode=importlib` | **PASS** | `324 passed, 0 failed, 0 skipped, 0 warnings` (`184.87s`, zero paid model calls) | [test-results.json](test-results.json) |
| Isolated Sandbox Suite | `Push-Location transfers-demo-app; ..\.venv\Scripts\python.exe -m pytest -q` | **PASS** | `6 passed, 0 failed` (`1.92s`) | [test-results.json](test-results.json) |
| Security & Reliability Benchmarks | `.\.venv\Scripts\python.exe evals\run_benchmarks.py` | **PASS** | `25/25 PASS` offline assertions (`PII Egress 8/8`, `SSRF 9/9`, `ROI 4/4`, `Failover 4/4`, `CAUSECALL_MAX_EVAL_MODEL_CALLS=0`) | [test-results.json](test-results.json) |
| Bounded Live Vertex AI Ablation | Preserved `run_matched_ablation_async(['S01', 'S11'])` (`causecall` / `global`) | **PASS** | `provider=vertex_ai` (`gemini-4-hydrogen`, `gemini-4-argon`): `mode_a` (Hydrogen hit `0.5`, `$0.000517`), `mode_b` (Adaptive hit `1.0`, `$0.00353`), `mode_c` (Full CauseCall hit `1.0`, `$0.003943`, `S01=agreed`, `S11=disputed`, `held_out_test_hit_rate=null`) | [live-vertex-eval.json](live-vertex-eval.json) |
| Frontend Production Build | `cd ui; npm run build` | **PASS** | `1590 modules`, `344.25 kB` JS, `48.25 kB` CSS (`8.22s`) | [test-results.json](test-results.json) |
| Live Local E2E Smoke | `scripts/smoke_e2e.py --out evidence/smoke-e2e-local.json` | **PASS** | `14/14 PASS` against live SQLite + isolated HTTP Sandbox (`0` paid model calls) | [smoke-e2e-local.json](smoke-e2e-local.json) |
| Playwright Browser QA | `scripts/run_browser_qa.py --out-dir evidence/screenshots` | **PASS** | `1440x900` (`1412ms`), `768x1024` (`500ms`), `360x800` (`786ms`), `0` console/page errors, `0` overflow | [browser-qa-report.json](screenshots/browser-qa-report.json) |
| Preflight Check | `scripts/preflight_check.py --json-out evidence/preflight-status.json` | **BLOCKED (Cloud)** | `PASS=7, BLOCKED=6` (`gcloud 594.0.1`, `gh 2.106.0`, ADC OK; Docker daemon stopped, external tokens unset) | [preflight-status.json](preflight-status.json) |
| Packaging & Deploy Script Syntax | `docker compose config --quiet`, `[scriptblock]::Create`, `bash -n` | **PASS** | `docker-compose.yml`, `deploy_gcp.ps1`, and `deploy_gcp.sh` validated syntactically | [test-results.json](test-results.json) |
| Fresh-Context Goldfish Audits | `26ba3d86` (full RC) + `f1eaa235` (focused hardening) + fixes | **PASS** | Zero remaining Critical/High issues; legacy ADK & Pi integrations retired cleanly | [EGM_REVIEW.md](EGM_REVIEW.md) |

---

## 2. Unexecuted, Blocked, and Pending Items

1. **Docker Image Build / Container Smoke**: `BLOCKED` on local host because Docker Desktop daemon is stopped.
2. **Cloud Run Deployment (`scripts/deploy_gcp.{ps1,sh}`)**: `NOT_DEPLOYED` during this pre-PR release mission; scripts were syntax-checked only.
3. **Human Live Microphone Voice UAT**: `PENDING_MANUAL` per [MANUAL_VOICE_EVALUATION.md](../docs/MANUAL_VOICE_EVALUATION.md) (`15` test cases). Automated WebSocket `gemini-3.8-live` framing, barge-in cancellation, and non-mutating speech approval policy passed unit/integration tests against mocks.
4. **External GitHub / Jira Write Tokens**: `NOT_CONFIGURED` in local environment; providers fail closed until operator credentials are supplied.

---

## 3. Operator Deployment Checklist (After PR Approval)

1. Ensure Docker Desktop or Cloud Build is available and Vertex AI billing + required Google Cloud APIs (`run`, `artifactregistry`, `cloudbuild`, `aiplatform`, `firestore`, `secretmanager`, `storage`) are enabled on project `causecall`.
2. Set `CAUSECALL_REVIEWER_ACCESS_CODE` and create Secret Manager entries (`causecall-session-secret`, `causecall-sandbox-shared-secret`, `causecall-a2a-token`, optional `GITHUB_TOKEN` / `JIRA_*`).
3. Execute `./scripts/deploy_gcp.ps1 -ProjectId "causecall" -Region "us-central1" -CloudLocation "global" -LiveLocation "asia-south1" -CreateFirestoreIfMissing` (or `./scripts/deploy_gcp.sh`).
4. Run `scripts/smoke_e2e.py`, `scripts/run_browser_qa.py`, and execute the 15-case [MANUAL_VOICE_EVALUATION.md](../docs/MANUAL_VOICE_EVALUATION.md) checklist against the live endpoint.
