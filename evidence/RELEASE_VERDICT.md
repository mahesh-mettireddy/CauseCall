# CauseCall Release Verdict

- **Project**: CauseCall (Team LeoForge — evolved from pinned TriagePilot commit `6b01dab3d7536d4fe1a85688fcd3de67611b326e`, MIT License)
- **Date**: 2026-12-05
- **Local Prototype & Security Gates**: **PASS**
- **Cloud Deployment & Live External Provider Gates**: **BLOCKED**
- **Overall Release Determination**: **CONDITIONAL GO** — Approved for source repository publication (`https://github.com/mahesh-mettireddy/CauseCall.git`), local full-stack execution/evaluation, and operator handoff; **NOT** certified as live-deployed on Cloud Run or verified against live GCP billing, Vertex Gemini Live audio, remote GitHub/Jira APIs, or Gemini Enterprise until operator prerequisites below are provisioned.

---

## 1. Executed Local Evidence (Observed After Final Code & UI Edits)

| Gate | Command / Script | Result | Exact Metrics / Scope | Evidence Artifact |
|---|---|---|---|---|
| Root Test Suite | `.venv\Scripts\python.exe -m pytest -q` | **PASS** | `316 passed, 0 failed, 0 skipped, 32 warnings` (`115.43s`) across baseline `eval/tests/`, Streams A–D, and `test_egm_fixes.py` | [test-results.json](test-results.json) |
| Isolated Sandbox Suite | `cd transfers-demo-app; ..\.venv\Scripts\python.exe -m pytest -q` | **PASS** | `6 passed, 0 failed` (`1.63s`) covering UTC/IST cutoff boundary, fee `ROUND_HALF_UP`, artifact stage/reset, tenant-scoped logs | [test-results.json](test-results.json) |
| Frontend Production Build | `cd ui; npm run build` | **PASS** | `tsc -b && vite build`, `1590 modules`, `316.40 kB` JS, `47.13 kB` CSS (`8.90s`) | [test-results.json](test-results.json) |
| Live Local E2E Smoke | `scripts/smoke_e2e.py --out evidence/smoke-e2e-local.json` | **PASS** | `14/14 PASS` against live uvicorn Sandbox + Main (`healthz`, `readyz`, `/.well-known/agent.json`, unauth `401`, reviewer session, `/api/sandbox/artifacts`, `early_morning_ist` `400 CutoffExceededException`, incident creation, SSE + `Last-Event-ID` replay, proposal edit invalidation `409`, reject, single-use approve + `sandbox_stage=VERIFIED` + replay `409`, `/mcp` 9 tools + unauth `401`) | [smoke-e2e-local.json](smoke-e2e-local.json) |
| Playwright Browser QA | `scripts/run_browser_qa.py --out-dir evidence/screenshots` | **PASS** | `1440x900` (`518ms`), `768x1024` (`406ms`), `360x800` (`672ms`), zero console/page errors, zero horizontal overflow, keyboard Tab verified, UI Sandbox execution captured | [browser-qa-report.json](screenshots/browser-qa-report.json) |
| Elephant–Goldfish Review | `egm-design` (`8022e7bf`), `egm-codebase-details` (`b4385e3c`, `14b482ea`) | **PASS (Local)** | Round 1 (`17` + `10` findings) & Round 2 (`9` findings: `2 High`, `6 Medium`, `1 Low`) adjudicated, fixed, and re-verified with zero remaining open Critical/High local defects | [EGM_REVIEW.md](EGM_REVIEW.md) |
| Secret & License Hygiene | `scripts/secret_license_scan.py` | **PASS** | `0` leaked credentials, MIT `LICENSE` + `NOTICE` verified intact | [test-results.json](test-results.json) |

---

## 2. Explicitly `BLOCKED` Remote / Cloud Gates (No Fabricated Passes)

Per [PREFLIGHT.md](PREFLIGHT.md) and [preflight-status.json](preflight-status.json) (`PASS=6, BLOCKED=7`):
1. **Docker Compose Live Container Smoke (`T16`)**: `docker-compose.yml` validated syntactically (`docker compose config --quiet`), but Docker Desktop daemon was stopped locally (`dockerDesktopLinuxEngine` pipe absent).
2. **Google Cloud Run & Firestore Live Deployment (`T18`)**: `gcloud` CLI is not installed in PATH on this workstation, and GCP projects accessible to local ADC (`maheshmettireddy55@gmail.com`) have `billingEnabled=False` / closed billing accounts (`triagepilot-dev` Firestore left untouched). Note `scripts/deploy_gcp.ps1` and `scripts/deploy_gcp.sh` are syntax-checked and pin `--max-instances=1` on both services.
3. **Gemini Live Native Audio & Vertex AI (`T12`)**: Neither `GEMINI_API_KEY` nor a billing-enabled Vertex AI project is active locally (probed Vertex Live returned `403`/`1008` billing required). Native WS bridge, AudioWorklet, PII scrubbing, barge-in cancellation, and labeled unavailable fallback are verified against `MockGenAILiveClient`.
4. **Live GitHub PR/Issue & Jira REST Mutations (`T11`)**: `GITHUB_TOKEN` and `JIRA_*` (`JIRA_BASE_URL`, `JIRA_PROJECT`, `JIRA_EMAIL`, `JIRA_API_TOKEN`) are absent in the local environment; providers are tested with mocks and fail closed when unconfigured.
5. **Gemini Enterprise A2A Invocation (`T19`)**: Requires deployed Cloud Run public URL (`T18`) and Gemini Enterprise app/admin role.
6. **Public URL Incognito / Multi-Network UAT (`T20`)**: Blocked pending `T18`.

---

## 3. Known Architectural Trade-Offs & Residual Risks

- **Single-Instance Cloud Run Limit (`--max-instances=1`)**: Process-local registries (`_A2A_TASK_MAP`, `_EVENT_BUS`, `_ACTIVE_VOICE_SOCKETS`, and legacy `InvestigationManager`) require `--max-instances=1` until backed by Redis/PubSub/Firestore for horizontal scaling.
- **Unredacted Native Audio Stream Notice**: Live microphone PCM reaches Gemini Live directly prior to text transcript `PIIGuard` redaction; UI and API expose explicit synthetic-data-only disclosure and persist zero raw audio.
- **Legacy Audit Store**: `engine/audit.py` file chain is retained only for upstream baseline compatibility; legacy `/api/audit/*`, `/api/investigations*`, `/api/eval/run`, and `/api/live/*` routes are gated outside `local` mode while CauseCall stores transactional scoped events in SQLite/Firestore.

---

## 4. Consolidated Operator Checklist to Unblock Cloud & Live Judging

1. **Billing & Project**: Redeem Gemini hackathon credits onto a dedicated GCP project (`billingEnabled=True`); enable `run.googleapis.com`, `artifactregistry.googleapis.com`, `cloudbuild.googleapis.com`, `aiplatform.googleapis.com`, `firestore.googleapis.com`, `secretmanager.googleapis.com`, and `discoveryengine.googleapis.com`.
2. **Install Tooling**: Install Google Cloud SDK (`gcloud` CLI + `gcloud auth login` / `gcloud auth application-default login`), and start Docker Desktop if validating containers locally.
3. **Create Secret Manager Secrets / Local `.env`**:
   - `causecall-session-secret` (`CAUSECALL_SESSION_SECRET`, >= 32 random chars)
   - `causecall-sandbox-shared-secret` (`SANDBOX_SHARED_SECRET`)
   - `causecall-a2a-token` (`CAUSECALL_A2A_TOKEN`)
   - Optional/Live providers: `GEMINI_API_KEY` (or `GOOGLE_GENAI_USE_VERTEXAI=true` + billed `GOOGLE_CLOUD_PROJECT`), `GITHUB_TOKEN` + `GITHUB_SANDBOX_REPO`, `JIRA_BASE_URL` + `JIRA_PROJECT` + `JIRA_EMAIL` + `JIRA_API_TOKEN`, `CAUSECALL_REVIEWER_ACCESS_CODE`.
4. **Deploy to Cloud Run**: Run `./scripts/deploy_gcp.ps1 -ProjectId "<PROJECT>" -Region "us-central1" -CreateFirestoreIfMissing` (or `.sh`), then run `scripts/smoke_e2e.py --base-url "<CLOUD_RUN_URL>"` and `scripts/run_browser_qa.py --base-url "<CLOUD_RUN_URL>"`.
5. **Gemini Enterprise A2A Registration**: Register `<CLOUD_RUN_URL>/.well-known/agent.json` in Gemini Enterprise using `<CAUSECALL_A2A_TOKEN>` and run an end-to-end incognito test against the live sandbox.
