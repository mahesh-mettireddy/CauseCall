# CauseCall

**Every incident has a cause. Just ask.**

CauseCall (Team LeoForge) is a voice-first root-cause triage and governed remediation platform evolved from [TriagePilot](docs/upstream_triagepilot/README.md). Instead of presenting a static monitoring dashboard or simulated workflow, CauseCall triggers real synthetic HTTP failures against an isolated transfers service sandbox, investigates root causes across live logs, pinned Git source revisions, and runbooks over a shared LangGraph + `InvestigationManager` pipeline and Streamable HTTP MCP server, enforces canonical hash + single-use challenge human approval before mutations, verifies before/after same-input regression on the fixed artifact before allowing incident closure, and records a tamper-evident SHA-256 audit ledger.

> [!NOTE]
> **Origin & License Notice:** CauseCall preserves the upstream MIT-licensed TriagePilot baseline (`mahesh-mettireddy/TriagePilot` @ `6b01dab3d7536d4fe1a85688fcd3de67611b326e`, baseline docs archived under `docs/upstream_triagepilot/`). See [LICENSE](LICENSE) and [NOTICE](NOTICE).

---

## Implemented Architecture & Key Modules

- **Isolated Synthetic Transfers Sandbox (`transfers-demo-app/`)**
  - Standalone FastAPI + SQLite service (`transfers-demo-app/app/main.py`, `sandbox_store.py`) with injected deterministic UTC/IST clock boundaries (`early_morning_ist` = `2026-10-13T19:00:00Z` / `00:30 IST`, `midday_ist`, `after_cutoff_ist`, `custom`), immutable `artifacts/bad/*` vs `artifacts/fixed/*` source snapshots, persistent SQLite ledger + idempotency store, structured PII-scrubbed JSONL runtime logs, real pytest regression execution, and `X-Sandbox-Secret` / Cloud Run IAM-protected `/api/artifacts/stage`.
  - Authenticated HTTP adapter in `causecall/integrations/sandbox_client.py` and `engine/adapters/live_adapter.py`.
- **Shared Investigation & Governance Core (`causecall/`, `engine/`)**
  - Canonical Pydantic v2 contracts and hexagonal ports (`causecall/contracts.py`, `causecall/ports.py`).
  - Dual-backend transactional persistence (`causecall/store.py`) supporting **local SQLite (`WAL`, `BEGIN IMMEDIATE`)** and **hosted Firestore Native (`@firestore.transactional` CAS)** with monotonic event sequence numbers, tenant scoping, and per-tenant SHA-256 hash-chained audit logs.
  - Shared investigation controller (`causecall/workflow.py`) using a thin **LangGraph** state graph delegating evidence retrieval, cross-checking, and judge gating to `engine/orchestrator.py` (`InvestigationManager`), accessible identically from REST turns, Voice Live, and A2A (`api/chat.py`, `api/a2a.py`).
  - **Streamable HTTP MCP Server** (`causecall/tool_registry.py`, mounted at `/mcp` via `MCPServer` lifespan) exposing scoped read/propose tools (no autonomous direct mutating external tools bypass `ActionService`).
  - **Governed Action & Reconciliation Engine** (`causecall/action_service.py`) requiring canonical payload digest, single-use `challenge_id`, optimistic incident/action revision checks, explicit confirmation phrase, edit-invalidates-proposal semantics, CAS reservation **outside** external network calls, per-effect marker reconciliation (`UNKNOWN` -> GET lookup before re-POST), real GitHub/Jira provider readback (`causecall/integrations/providers.py`), and blocked incident closure until the approved fixed artifact passes before/after regression.
- **Native Gemini Live Voice & Accessible Three-View UI (`api/voice_live.py`, `causecall/voice_gateway.py`, `ui/`)**
  - Bidirectional WebSocket gateway (`/api/voice/live`) enforcing strict Origin allowlists, signed session/scope/quota validation, 64 KB frame limits, zero raw audio disk/DB persistence, explicit unredacted upstream audio egress disclosure, `AudioWorklet` PCM capture/playback (`ui/public/pcm-worklet.js`), turn-generation barge-in cancellation, and explicitly labeled degraded text fallback when Gemini Live credentials are absent.
  - Responsive WCAG-conscious React/Tailwind UI (`ui/src/App.tsx`, `WorkspaceScreen.tsx`, `IncidentsScreen.tsx`, `SandboxScreen.tsx`) with immediate shell rendering, typed artifact cards, SSE streaming with `Last-Event-ID` replay, canonical `ApprovalCard`, `AuditDrawer`, and bounded `ReviewerSessionModal`.
- **Security, QA & Deployment Tooling (`scripts/`, `tests/`)**
  - Signed `HttpOnly SameSite=Lax` cookie + CSRF + tenant isolation (`causecall/auth.py`), chunked & header 413 body size limit (`api/main.py`), gated dev routes in non-local mode, parameterized Cloud Run deploy scripts (`scripts/deploy_gcp.ps1`, `scripts/deploy_gcp.sh`), live smoke harness (`scripts/smoke_e2e.py`), Playwright responsive QA (`scripts/run_browser_qa.py`), secret/license hygiene scanner (`scripts/secret_license_scan.py`), and preflight detector (`scripts/preflight_check.py`).

---

## Local Verification Status vs. External / Cloud Blockers

All capabilities are reported strictly from executed runs (see [docs/REQUIREMENTS_TRACEABILITY.md](docs/REQUIREMENTS_TRACEABILITY.md), `evidence/`, and `evidence/RELEASE_VERDICT.md`):

- **Local Automated Suite (`pytest -q`)**: Passed (`316 passed, 0 skipped` on root suite + `6 passed` in `transfers-demo-app/tests/` — see `evidence/test-results.json`). Covers all 270 upstream baseline tests in `eval/tests/`, Workstream A (`test_sandbox_stream_a.py`), Workstream B (`test_workflow_stream_b.py`), Workstream C (`test_voice_stream_c.py`), Workstream D security/adversarial tests (`test_security_release_d.py`), and Goldfish remediation regressions (`test_egm_fixes.py`).
- **Live Local End-to-End Smoke (`scripts/smoke_e2e.py`)**: `14/14 PASS` against real Sandbox + Main uvicorn servers (health, readiness, `/.well-known/agent.json`, auth/CSRF enforcement, `/api/sandbox/artifacts`, live `early_morning_ist` failure + incident creation, SSE + `Last-Event-ID` replay, proposal edit-invalidation + reject + single-use approve + replay `409`, `/mcp` `initialize`/`tools/list`).
- **Playwright Browser QA (`scripts/run_browser_qa.py`)**: `PASS` across `1440x900`, `768x1024`, and `360x800` viewports (zero console/page errors, zero horizontal overflow, sub-second shell render, keyboard Tab navigation, live Sandbox execution in Chrome/Chromium).
- **Secret & License Scan (`scripts/secret_license_scan.py`)**: `PASS` (`0` findings; `LICENSE` & `NOTICE` verified).
- **Currently `BLOCKED` External / Cloud Prerequisites** (verified via `scripts/preflight_check.py`):
  - **GCP Cloud Run / Firestore Deployment**: `gcloud` CLI not installed in PATH on build host and GCP billing disabled on checked user projects (`billingEnabled=False`).
  - **Gemini Live Native Audio E2E / Noisy Mixed-Language Acoustic UAT**: No `GEMINI_API_KEY` or billing-enabled Vertex AI project configured locally (`Unavailable • Text Fallback` renders honestly when unconfigured).
  - **Live GitHub PR & Jira Ticket External Mutations**: Real client implementations (`causecall/integrations/providers.py`) await runtime `GITHUB_TOKEN` and `JIRA_*` credentials; fail closed as `BLOCKED` without faking remote receipts.
  - **Docker Compose Live Container Smoke**: Docker Desktop daemon stopped on build host during verification (`docker-compose.yml` validated syntactically via `docker compose config --quiet`).
  - **Gemini Enterprise A2A Registration**: Awaits deployed public Cloud Run URL and configured Gemini Enterprise app/admin access.

---

## Quickstart (Local Development)

### Prerequisites
- Python 3.11+, Node.js 20+ / npm 10+
- Copy `.env.example` to `.env` and set optional provider keys (`GEMINI_API_KEY` or `GOOGLE_GENAI_USE_VERTEXAI=true` + `GOOGLE_CLOUD_PROJECT`, `GITHUB_TOKEN`, `JIRA_*`). Locally, SQLite mode runs out of the box with zero external database setup.

### 1. Install Dependencies & Build UI
```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
cd ui; npm ci; npm run build; cd ..
```

### 2. Run Isolated Transfers Sandbox (Terminal 1)
```powershell
$env:SANDBOX_DEFAULT_ARTIFACT = "bad"
$env:SANDBOX_SHARED_SECRET = "local-dev-secret"
.\.venv\Scripts\python.exe -m uvicorn app.main:app --app-dir transfers-demo-app --host 127.0.0.1 --port 8081
```

### 3. Run CauseCall Main API & UI (Terminal 2)
```powershell
$env:CAUSECALL_MODE = "local"
$env:STATE_BACKEND = "sqlite"
$env:SANDBOX_URL = "http://127.0.0.1:8081"
$env:SANDBOX_SHARED_SECRET = "local-dev-secret"
.\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8080
```
Open `http://127.0.0.1:8080` in Chrome/Edge (or run Vite dev server on `:5173` via `cd ui && npm run dev`).

### 4. Run Verification & QA Harnesses
```powershell
.\.venv\Scripts\python.exe scripts/secret_license_scan.py
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe scripts/preflight_check.py --json-out evidence/preflight-status.json
.\.venv\Scripts\python.exe scripts/smoke_e2e.py --base-url http://127.0.0.1:8080
.\.venv\Scripts\python.exe scripts/run_browser_qa.py --base-url http://127.0.0.1:8080
```

### 5. Docker Compose / Google Cloud Run Deployment
```powershell
# Local two-container deployment
docker compose up --build

# Parameterized Cloud Run deployment (requires enabled billing, gcloud CLI, Artifact Registry, Firestore)
./scripts/deploy_gcp.ps1 -ProjectId "<YOUR_GCP_PROJECT_ID>" -Region "us-central1" -CreateFirestoreIfMissing
```

---

## Documentation & Evidence Index
- [Architecture & Specs](docs/ARCHITECTURE.md)
- [ADR Decision Log](docs/ADR_LOG.md)
- [Task Tracker](docs/TASKS.md)
- [Requirements Traceability](docs/REQUIREMENTS_TRACEABILITY.md)
- [Security & Privacy Invariants](docs/SECURITY.md)
- [Cloud Deployment Runbook](docs/DEPLOYMENT.md)
- [Independent EGM Review](evidence/EGM_REVIEW.md) & [Release Verdict](evidence/RELEASE_VERDICT.md)
