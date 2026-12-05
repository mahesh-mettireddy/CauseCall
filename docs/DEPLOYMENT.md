# CauseCall Deployment & Operations Guide

## Overview

CauseCall is deployed as two decoupled services:
1. **CauseCall Application Server (`causecall`)**: Public-facing container serving the React UI, WebSocket voice gateway, REST endpoints, MCP server, and LangGraph investigation controller.
2. **CauseCall Sandbox (`causecall-sandbox`)**: Private internal service hosting the synthetic transfers runtime, injected clock controller, and automated regression test suite.

---

## Preflight Prerequisites

Before deploying to Google Cloud, ensure the following prerequisites are met:
- **Google Cloud SDK (`gcloud`)**: Installed and authenticated (`gcloud auth login`).
- **Target Project**: A dedicated Google Cloud project (e.g. `causecall`) with billing enabled.
- **Application Default Credentials (ADC)**: Configured for local development (`gcloud auth application-default login`).
- **Firestore Native Database**: A default Firestore database in Native mode (e.g., location `nam5` or `eur3`).
- **Artifact Registry**: A Docker repository named `causecall` in the target deployment region.
- **Secret Manager**: Configured secret entries for API credentials (see [Secret Management](#secret-management)).

---

## Local Deployment & Verification

### 1. Local Compose Deployment
Run both services in isolated local containers:
```bash
docker compose up --build -d
```
- Main Service: `http://127.0.0.1:8080`
- Sandbox Service: `http://127.0.0.1:8081`

Verify service health:
```bash
curl -fsS http://127.0.0.1:8080/healthz
curl -fsS http://127.0.0.1:8081/healthz
```

### 2. Local Preflight & Hygiene Scanning
```powershell
# Preflight checks (offline mode skips external provider probes)
python scripts/preflight_check.py --offline

# Secret hygiene and license attribution audit
python scripts/secret_license_scan.py
```

---

## Google Cloud Run Deployment

Deployment is fully automated using parameterized scripts that enforce:
- Non-root container execution
- Ephemeral filesystem safety
- Private sandbox networking (`--no-allow-unauthenticated`)
- Dedicated service accounts with least-privilege IAM bindings
- Cloud Storage evidence bucket integration
- Secret Manager IAM bindings

### Deployment Automation

#### PowerShell (Windows):
```powershell
./scripts/deploy_gcp.ps1 `
    -ProjectId "causecall" `
    -Region "us-central1" `
    -CloudLocation "global" `
    -LiveLocation "asia-south1" `
    -TextModel "gemini-4-hydrogen" `
    -ProModel "gemini-4-argon" `
    -LiveModel "gemini-3.8-live" `
    -EvidenceBucket "causecall-evidence-artifacts" `
    -CreateFirestoreIfMissing
```

#### Bash (Linux / macOS):
```bash
./scripts/deploy_gcp.sh \
    --project-id "causecall" \
    --region "us-central1" \
    --create-firestore
```

---

## IAM & Security Architecture

### Dedicated Service Accounts
1. **Main Runner Service Account (`causecall-runner@PROJECT_ID.iam.gserviceaccount.com`)**:
   - `roles/aiplatform.user` (Vertex AI API invocation)
   - `roles/datastore.user` (Firestore transactional persistence)
   - `roles/logging.logWriter` (Cloud Logging)
   - `roles/secretmanager.secretAccessor` (Mounted Secret Manager secrets)
   - `roles/run.invoker` on the private `causecall-sandbox` service
2. **Sandbox Runner Service Account (`causecall-sandbox-runner@PROJECT_ID.iam.gserviceaccount.com`)**:
   - Isolated execution with zero access to external APIs or production credentials.

### Ingress & Network Isolation
- `causecall`: Configured with `--allow-unauthenticated` for public UI shell access. All internal state and mutations are protected by session authentication and CSRF validation.
- `causecall-sandbox`: Configured with `--no-allow-unauthenticated`. Invocations require an authenticated Google Cloud IAM identity token from `causecall-runner`.

---

## Secret Management

Secrets must never be stored in code, build arguments, or environment variables. Deploy scripts automatically bind configured Secret Manager secrets if they exist in the target project:

| Secret Name | Target Container Environment Variable | Notes |
|---|---|---|
| `causecall-gemini-api-key` | `GEMINI_API_KEY` | Optional when using Vertex AI ADC |
| `causecall-github-token` | `GITHUB_TOKEN` | Fine-grained PAT for PR generation |
| `causecall-jira-api-token` | `JIRA_API_TOKEN` | Jira Cloud API token |
| `causecall-sandbox-shared-secret` | `SANDBOX_SHARED_SECRET` | Shared secret for sandbox authentication |
| `causecall-reviewer-access-code` | `CAUSECALL_REVIEWER_ACCESS_CODE` | Optional access code for restricted sessions |
| `causecall-session-secret` | `CAUSECALL_SESSION_SECRET` | Secret key for signing session cookies |

---

## Cost Controls & Quota Guardrails

To prevent unexpected compute and API consumption, CauseCall applies strict resource constraints:

- **Scale-to-Zero Compute**: Both Cloud Run services set `--min-instances=0`. No billing accrues while idle.
- **Instance Caps**:
  - `causecall`: `--max-instances=2`, `--concurrency=5`, `--memory=2Gi`, `--cpu=1`, `--timeout=900`
  - `causecall-sandbox`: `--max-instances=1`, `--memory=512Mi`, `--cpu=1`
- **Application Quotas**:
  - `DEMO_QUOTA_TURNS=40`: Maximum conversation turns per demo session.
  - `DEMO_QUOTA_VOICE_SECONDS=600`: Maximum voice streaming duration per demo session.
- **Cloud Billing Alerts**: Operators should establish budget alerts ($5, $10, $15) in Cloud Billing to monitor spend velocity.

---

## Rollback & Emergency Procedures

### 1. Traffic Rollback to Previous Revision
To immediately redirect 100% of traffic to a previous known-healthy revision:
```bash
# Roll back main service
gcloud run services update-traffic causecall \
    --to-revisions PREVIOUS_REVISION=100 \
    --region us-central1 \
    --project causecall

# Roll back sandbox service
gcloud run services update-traffic causecall-sandbox \
    --to-revisions PREVIOUS_SANDBOX_REVISION=100 \
    --region us-central1 \
    --project causecall
```

### 2. Emergency Stop (Scale to Zero)
To immediately halt all inbound traffic and container execution:
```bash
gcloud run services update causecall \
    --max-instances=0 \
    --region us-central1 \
    --project causecall
```

---

## Enterprise Multi-Agent Interoperability (A2A)

CauseCall exposes an Agent-to-Agent (A2A) discovery manifest at `/.well-known/agent.json`:
- Deployed Cloud Run URL acts as the canonical agent base.
- Inbound A2A interactions are restricted to read-only evidentiary queries by default.
- Authenticated multi-agent mesh callers must provide signed Bearer credentials.
