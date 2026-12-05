# CauseCall Preflight Matrix

Recorded: 2026-12-05T10:40:27Z (from `scripts/preflight_check.py --json-out evidence/preflight-status.json`)
Workspace: `c:\Users\Admin\Dev\causecall`
Branch: `feat/causecall-release`

## Environment & Tooling Matrix

| Check | Status | Observed Details |
|---|---|---|
| Python / venv | PASS | Python `3.11.11` in `.venv`; `fastapi`, `pydantic`, `httpx`, `google.genai`, `langgraph`, `mcp`, `pytest`, `yaml` installed |
| Node / npm | PASS | Node `v22.19.0`, npm `10.9.3` |
| Git | PASS | `git 2.51.0.windows.1`, branch `feat/causecall-release` |
| GitHub CLI (`gh`) | PASS | `gh 2.106.0`, authenticated as `mahesh-mettireddy` |
| Browser / Playwright | PASS | Playwright package and Chromium browser cache installed |
| `gcloud` CLI | PASS | `Google Cloud SDK 594.0.1`, active account `maheshmettireddy55@gmail.com`, configured project `causecall` |
| Google ADC | PASS | Authorized-user ADC present with quota project configured |
| Bounded Vertex AI Probe | PASS | Explicit `GOOGLE_GENAI_USE_VERTEXAI=true GOOGLE_CLOUD_PROJECT=causecall GOOGLE_CLOUD_LOCATION=global` verified `gemini-4-hydrogen` and `gemini-4-argon` (`evidence/live-vertex-eval.json`) |
| Docker Daemon | BLOCKED | Docker CLI `29.9.3` installed; Docker Desktop Linux engine pipe absent (`daemon_running=false`) |
| Default Shell Vertex / Firestore Env | BLOCKED | `GEMINI_API_KEY` / `GOOGLE_GENAI_USE_VERTEXAI` / `FIRESTORE_PROJECT` unset in default shell unless supplied explicitly (`preflight_check.py`) |
| External GitHub Write Token | BLOCKED | `GITHUB_TOKEN`, `GITHUB_REPO`, `GITHUB_SANDBOX_REPO` unset (`NOT_CONFIGURED`); external PR/issue writes fail closed |
| External Jira Credentials | BLOCKED | `JIRA_BASE_URL`, `JIRA_PROJECT`, `JIRA_EMAIL`, `JIRA_API_TOKEN` unset (`NOT_CONFIGURED`) |
| Reviewer Access Code | BLOCKED | `CAUSECALL_REVIEWER_ACCESS_CODE` unset (dev/visitor/reviewer unified open admission locally; set explicit code before public exposure) |
| Cloud Run Deployment | NOT_DEPLOYED | Intentionally not executed during release candidate verification (`scripts/deploy_gcp.{ps1,sh}` syntax-validated only) |
| Manual Voice Audio UAT | PENDING_MANUAL | `docs/MANUAL_VOICE_EVALUATION.md` (`15` cases, `9` latency fields) awaits live human microphone/audio session testing |
