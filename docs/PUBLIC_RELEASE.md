# CauseCall Public Release & Runtime Quota Operations

## 1. Live Production Endpoints (GCP Project `causecall`, Region `asia-south1`)

- **Public Application URL**: `https://causecall-staging-vwwtwgefpa-el.a.run.app`
  - Service: `causecall-staging` (Revision `causecall-staging-00024-jr2`, `--allow-unauthenticated`, `min-instances=0`, `max-instances=1`, `concurrency=20`, `memory=2Gi`, `cpu=2`)
  - Image: `asia-south1-docker.pkg.dev/causecall/causecall/causecall@sha256:f338b59526b578680190432942c3533ba6790500019a6a3392a9d6d5919af6e9` (`761115b5dda4d6e258099d628d3648e166a02367`)
- **Private Sandbox Service**: `https://causecall-sandbox-staging-vwwtwgefpa-el.a.run.app`
  - Service: `causecall-sandbox-staging` (Revision `causecall-sandbox-staging-00008-hcb`, `--no-allow-unauthenticated`, IAM invoker restricted strictly to `causecall-runner@causecall.iam.gserviceaccount.com`)
  - Image: `asia-south1-docker.pkg.dev/causecall/causecall/causecall-sandbox@sha256:6623b645d9a6ba6c15a29402c3533ba6790500019a6a3392a9d6d5919af6e9` (`761115b5dda4d6e258099d628d3648e166a02367`)
- **Cloud Build Provenance**: Build ID `74fff5f7-e6f3-4282-90f9-d41308a03793` (`SUCCESS`), GitHub CI Run `47549962873` (`success` across all 3 jobs including Trivy scan)
- **State & Storage**: Firestore Native `(default)` in `asia-south1`, Private GCS evidence bucket `gs://causecall-evidence-125491612693` (UBLA + Public Access Prevention enforced)

## 2. Public Surface Hardening & Visitor Access Model

- **Zero-Login Visitor Workspace**: Public visitors receive an isolated per-visitor session (`role=visitor`, unique `tenant_id`, HMAC-signed Bearer/cookie token + CSRF token) on `POST /api/demo/session` without requiring credentials.
- **External Write Isolation**: Visitors cannot trigger external GitHub or Jira mutations (`403 Forbidden`), while sandbox remediation staging, before/after verification, and redacted GCS evidence export run strictly inside their isolated tenant boundary.
- **Locked Public Route Surface**:
  - `/docs`, `/redoc`, `/openapi.json` return `404` in live mode.
  - `/api/eval/results` and `/api/live/files` return `403`.
  - `/api/admin/quotas`, `/api/metrics/*`, `/api/connectors/live/*`, `/api/scenarios`, `/api/bundles/*`, `/api/profile` require authentication; `/api/admin/quotas` requires constant-time `CAUSECALL_ADMIN_TOKEN` / `CAUSECALL_A2A_TOKEN` Bearer auth (returns `401` for visitor/reviewer tokens).
  - `causecall-sandbox-staging` returns `403` to all unauthenticated Internet requests.

## 3. Durable Runtime Quota Controls (`config/runtime_quotas`)

All consumption guardrails are stored in Firestore `config/runtime_quotas` (`RuntimeQuotaConfig`) and enforced dynamically on every session admission, turn, Vertex AI SDK provider invocation (`AIRuntime`, including retries & fallbacks), and live WebSocket audio connection (`VoiceLiveGateway` 1-second quota loop) — **zero Docker rebuild or Cloud Run redeploy required**, while historical `quota_daily` counters (`session_count`, `voice_seconds_used`), receipts, and hash-chained audit logs remain intact.

| Control | Testing / Demo Preset (`--preset testing`) | Sustainable Production Preset (`--preset sustainable`) | Emergency Lockdown (`--preset lockdown`) |
|---|---|---|---|
| Daily visitor sessions | `200` | `30` | `1` (blocked by shutdown) |
| Concurrent visitor sessions | `12` | `4` | `1` |
| Concurrent live voice sessions | `4` | `2` | `0` (`voice_enabled=false`) |
| Voice duration per session (sec) | `600` (10 min) | `300` (5 min) | `0` |
| Aggregate daily voice duration (sec) | `7200` (120 min) | `3600` (60 min) | `0` |
| Conversation turns per session | `40` | `20` | `1` |
| Reasoning attempts per session | `12` | `5` | `1` |
| Complex escalations (`gemini-4-argon`) | `3` | `1` | `0` |
| Voice availability (`voice_enabled`) | `true` | `true` | `false` |
| Emergency kill switch (`emergency_shutdown`) | `false` | `false` | `true` (`HTTP 503` on active tokens & `/readyz`, `1008` on active WS) |

## 4. Administrator Management Commands

```powershell
# Inspect current runtime quotas & daily usage counters (Direct Firestore via ADC)
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall show

# Raise allowances temporarily for manual UAT & demo recording (current active preset)
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset testing --updated-by operator

# Switch dynamically to sustainable post-demo production limits (preserves daily usage & receipts)
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset sustainable --updated-by operator

# Custom fine-grained override (example: cap daily voice at 1800s and complex escalations at 1)
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --daily-voice-seconds 1800 --complex-escalations 1

# Or call HTTPS admin endpoint with Secret Manager admin token (causes zero Cloud Run downtime)
$tok = gcloud secrets versions access latest --secret=causecall-a2a-token --project=causecall
.venv\Scripts\python.exe scripts\manage_quotas.py --url "https://causecall-staging-vwwtwgefpa-el.a.run.app" --token $tok --preset sustainable

# Instant software kill switch (blocks all active sessions, voice streams & provider calls without redeploy)
.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset lockdown --note "incident-stop"

# Infrastructure hard stop (scales Cloud Run instances immediately to zero)
gcloud run services update causecall-staging --max-instances=0 --region asia-south1 --project causecall
```

## 5. Observed Live Public Acceptance Verification

Verified against `https://causecall-staging-vwwtwgefpa-el.a.run.app` (`761115b`, `causecall-staging-00024-jr2` & `causecall-sandbox-staging-00008-hcb`):
- `scripts/smoke_e2e.py --timeout 240`: **14/14 PASS** (live Vertex AI reasoning turn, SSE live + replay, proposal edit-invalidation & reject, Firestore approval & receipt, MCP `initialize` + 9 tools + `401` unauth guard).
- `scripts/run_browser_qa.py`: **PASS** across Desktop `1440x900` (`969ms`), Tablet `768x1024` (`687ms`), and Mobile `360x800` (`674ms`) with `0` console/page errors, `0` horizontal overflow, verified keyboard navigation, and live UI sandbox execution.
- Live acceptance & security checks (`evidence/prod-acceptance-results.json`):
  - Visitor multi-tenant isolation & anonymous zero-login creation: **PASS**
  - Admin quota API isolation (`401` visitor / `200` admin): **PASS**
  - Attachment PII scrubbing (`ops-test@example.com` redacted, SHA-256 `55cc0fb2...`): **PASS**
  - Visitor external mutation denial (`create_github_issue` -> `403`): **PASS**
  - Verified remediation regression closure (`/api/incidents/{id}/verify` -> `before_ok=false`, `after_ok=true`, real 8-test pytest suite passed inside `causecall-sandbox-staging`, `verified=true`, `closed=true`): **PASS**
  - Redacted report export to private GCS (`gs://causecall-evidence-125491612693/tenants/.../report.json`): **PASS**
  - Public route hardening (`/docs`, `/redoc`, `/openapi.json` -> `404`; `/api/eval/results` -> `403`; sandbox -> `403`): **PASS**
  - Live `gemini-3.8-live` readiness (`asia-south1`, `state=ready`, dynamic quota `600s` -> `300s` -> `unavailable`): **PASS**
  - Non-redeploy runtime limit tightening & emergency kill switch (`HTTP 429`/`503`) preserving historical daily usage (`session_count=51`): **PASS**
- **Human Microphone Audio UAT**: Pending interactive operator completion using live microphone on `https://causecall-staging-vwwtwgefpa-el.a.run.app` (`docs/MANUAL_VOICE_EVALUATION.md`, cases `MVC-04..08`, `MVC-11..13`).
