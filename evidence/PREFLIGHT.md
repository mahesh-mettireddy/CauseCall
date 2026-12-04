# CauseCall Preflight Matrix

Recorded: 2026-12-05T04:10:00+05:30
Workspace: `c:\Users\Admin\Dev\causecall`
Baseline Git Commit: `30bd903e43807ae7de8feea72ac8bd3666ac7aa5` (imported from `https://github.com/mahesh-mettireddy/TriagePilot.git` @ `6b01dab3d7536d4fe1a85688fcd3de67611b326e`, MIT License)

## Environment & Tooling Matrix

| Check | Status | Observed Details |
|---|---|---|
| OS & Hardware | PASS | Windows PowerShell 5.1 (Build 26100.9444), 8.45 GB RAM, 8 logical CPUs (parallelism capped at 3-4 workers) |
| Git | PASS | `git 2.51.0.windows.1`; independent repo initialized on `main`; no push to upstream TriagePilot |
| Python / uv | PASS | Python `3.11.11` in `.venv` via `uv 0.11.3`; Python `3.11.9` & `3.13` available on host |
| Node / npm | PASS | Node `v22.19.0`, npm `10.9.3` |
| Baseline pytest (`pytest -q`) | PASS | `270 passed, 18 warnings in 35.85s` (exit `0`) against pinned baseline |
| Baseline UI (`npm ci && npm run build`) | PASS | `npm ci` exit `0` (137 packages), `tsc -b && vite build` exit `0` (`dist/assets/index-DDOugJZs.js`, 6.90s) |
| GitHub CLI (`gh`) | PASS | `gh 2.106.0`, authenticated as `mahesh-mettireddy` (scopes: `gist`, `read:org`, `repo`, `workflow`); `mahesh-mettireddy/causecall` not yet created |
| Antigravity / EGM Plugin | PASS | `agy 1.5.20`; `egm (enabled, 0.1.1)` with 8 skills (`egm-review`, etc.) and 10 `egm-*` subagents |
| Browser / Playwright | PASS | Chrome installed; `playwright 1.64.0` + `$LOCALAPPDATA\ms-playwright` present |
| Docker Desktop | STOPPED | Docker CLI `29.9.3` installed (`DockerDesktop` present), daemon not running (`dockerDesktopLinuxEngine` pipe absent) |
| `gcloud` CLI | BLOCKED | `gcloud` command not found in PATH or standard install directories; WSL Ubuntu-24.04 has no `gcloud` |
| Google ADC | PASS (Auth) / BLOCKED (Billing) | `$APPDATA\gcloud\application_default_credentials.json` valid for `maheshmettireddy55@gmail.com`; 7 GCP projects visible via CRM API, all with `billingEnabled=False`; both billing accounts `open=False` |
| Gemini Vertex AI & Live API | BLOCKED | Tested `us-central1` & `global` (`gemini-2.5-flash`, `gemini-3.8-flash`, `gemini-live-2.5-flash-native-audio`, `gemini-3.8-live`): failed with HTTP `403 PERMISSION_DENIED` / Live `1008` ("requires billing to be enabled on project #triagepilot-dev"). No `GOOGLE_API_KEY` or `GEMINI_API_KEY` set in env |
| Firestore (triagepilot-dev) | PASS (Probe) / RESERVED | Reachable on `triagepilot-dev`, existing TriagePilot collections (`audit_chain`, `investigations`) left untouched; dedicated CauseCall project needed |
| Gemini Enterprise A2A Admin | BLOCKED | Dependent on billed GCP project + Discovery Engine / Gemini Enterprise app access |
| Jira Sandbox Credentials | BLOCKED | `JIRA_BASE_URL`, `JIRA_PROJECT`, `JIRA_EMAIL`, `JIRA_API_TOKEN` not present in environment |

## Consolidated Operator Prerequisites (Required for Cloud / Live Provider Gates)
1. **Dedicated GCP Project & Credit Redemption**: Link the Gemini Hackathon billing credit to a dedicated billing account and project (do not reuse/overwrite TriagePilot resources), enable billing, and enable APIs: `run.googleapis.com`, `artifactregistry.googleapis.com`, `cloudbuild.googleapis.com`, `aiplatform.googleapis.com`, `firestore.googleapis.com`, `secretmanager.googleapis.com`, `discoveryengine.googleapis.com`.
2. **Install/Verify `gcloud` CLI** (and start Docker Desktop if testing local Compose containers).
3. **Provider Credentials (Local `.env` / Secret Manager, never pasted in chat)**:
   - Either `GOOGLE_GENAI_USE_VERTEXAI=true` + billed `GOOGLE_CLOUD_PROJECT` + `GOOGLE_CLOUD_LOCATION` (plus ADC) and/or `GEMINI_API_KEY` for Live API testing.
   - `GITHUB_TOKEN` (fine-grained PAT scoped to sandbox repo) + `GITHUB_SANDBOX_REPO` (e.g., `mahesh-mettireddy/causecall-sandbox` or allowed target repo for issues/remediation PRs).
   - `JIRA_BASE_URL`, `JIRA_PROJECT`, `JIRA_EMAIL`, `JIRA_API_TOKEN` for Jira sandbox ticket creation/assignment.
   - `CAUSECALL_REVIEWER_ACCESS_CODE` (or bounded demo secret) for authenticated reviewer sessions.
4. **Gemini Enterprise Registration**: Verify Enterprise app/admin role and register the deployed A2A endpoint once Cloud Run is live.
