# CauseCall — Engineering Handoff (Transfer to Codex)

**Date (UTC):** 2026-12-05  
**Target Branch:** `feat/causecall-release` (PR `#1`, open against `main` — do **not** merge `main`)  
**Cloud Run Deployed Source SHA (previous commit):** `f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16`  
**Latest Workspace Fixes + Handoff:** Committed on `feat/causecall-release` on top of `f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16` (not yet deployed to Cloud Run).

---

## 1. Existing Google Cloud Infrastructure (`causecall`)

- **Project ID / Number:** `causecall` / `125491612693`
- **Primary Cloud Run & Storage Region:** `asia-south1` (Mumbai)
- **Vertex AI Locations & Models:**
  - `GOOGLE_CLOUD_LOCATION=global`: `gemini-4-hydrogen`, `gemini-4-argon`
  - `GEMINI_LIVE_LOCATION=asia-south1`: `gemini-3.8-live`
- **Artifact Registry:** `asia-south1-docker.pkg.dev/causecall/causecall` (Docker repo `causecall` in `asia-south1`)
- **Firestore Database:** `(default)` Firestore Native in `asia-south1`
  - Main app env: `STATE_BACKEND=firestore`, `FIRESTORE_PROJECT=causecall`
  - Sandbox env: `SANDBOX_STATE_BACKEND=firestore`, `FIRESTORE_PROJECT=causecall`
- **GCS Bucket:** `gs://causecall-evidence-125491612693` in `asia-south1`
  - Configured with `--uniform-bucket-level-access` and `--public-access-prevention`.
- **Service Accounts & Least-Privilege IAM:**
  - `causecall-runner@causecall.iam.gserviceaccount.com`
    - Project roles: `roles/aiplatform.user`, `roles/datastore.user`, `roles/logging.logWriter`
    - Bucket role on `gs://causecall-evidence-125491612693`: `roles/storage.objectAdmin`
    - Sandbox Cloud Run service (`causecall-sandbox-staging`): `roles/run.invoker`
    - Secret Manager: `roles/secretmanager.secretAccessor` on all 4 secrets below
  - `causecall-sandbox-runner@causecall.iam.gserviceaccount.com`
    - Project role: `roles/datastore.user`
    - Secret Manager: `roles/secretmanager.secretAccessor` on `causecall-sandbox-shared-secret`
  - `125491612693-compute@developer.gserviceaccount.com`
    - Project role: `roles/cloudbuild.builds.builder` (required for `gcloud builds submit` source tarball access in `gs://causecall_cloudbuild`)
- **Secret Manager Secrets (names only; values never logged or committed):**
  - `causecall-session-secret`
  - `causecall-sandbox-shared-secret`
  - `causecall-a2a-token`
  - `causecall-reviewer-access-code`

---

## 2. Cloud Build History & Artifact Registry Image Digests

1. **Build `050510c4-375b-49c9-871e-03edb2e72d75`** — `SUCCESS` (`2026-12-05T12:58:50Z` → `13:02:26Z`, SHA `e6b9c457cab3d2af06ac0b33d90fa7ce1bfde954`; main service failed startup before lazy-`eval` fix).
2. **Build `84bff165-8702-48a7-8baf-76889e260ff0`** — `SUCCESS` (`2026-12-05T13:21:03Z` → `13:24:50Z`, SHA `f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16`):
   - **Main image (`causecall:f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16`):**
     `sha256:619f7fa76f9339354da764ad143e91f2479c6ce4dbcbe784b4b9ac0a699c575d`
   - **Sandbox image (`causecall-sandbox:f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16`):**
     `sha256:949f5bf322003aded7bbe26da5b3a09fe7149152a2e9d480ef7ea059f9a604a5`

---

## 3. Existing Cloud Run Services & Deployment Status

Both services are deployed in `asia-south1` from commit `f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16` with `--no-allow-unauthenticated`, `min-instances=0`, `max-instances=1`:

- **Main staging (`causecall-staging`):**
  - **URLs:** `https://causecall-staging-vwwtwgefpa-el.a.run.app`, `https://causecall-staging-125491612693.asia-south1.run.app`
  - **Latest Ready Revision:** `causecall-staging-00003-87m`
  - **Authorized Invoker:** `user:maheshmettireddy55@gmail.com` (`roles/run.invoker`)
  - **Observed `/readyz` via proxy:** HTTP `200`, `ai_mode=vertex_ai`, `execution_mode=live`, `voice_live.configured=true` (`gemini-3.8-live` in `asia-south1`), `sandbox_ready=true`, `state_backend=firestore`, `state_backend_ready=true`.
  - **Unauthenticated probe (`/`):** HTTP `403`.
- **Private sandbox staging (`causecall-sandbox-staging`):**
  - **URL:** `https://causecall-sandbox-staging-vwwtwgefpa-el.a.run.app`
  - **Latest Ready Revision:** `causecall-sandbox-staging-00002-vvk`
  - **Authorized Invoker:** `causecall-runner@causecall.iam.gserviceaccount.com` (`roles/run.invoker`)
  - **Unauthenticated probe (`/health`):** HTTP `403`.

**Current Status:** Restricted staging is running **`f65a79f`**, **not** the newest code/fix commit described in Section 4 below. Do **not** expose public traffic (`--allow-unauthenticated`) until full validation & manual voice testing complete.

---

## 4. Completed Deployment Fixes (Since Initial Cloud Preflight)

### Already Deployed in `f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16`
- `api/main.py`: Made `eval/` imports lazy inside `/api/eval/results` and `/api/eval/run` (returning `503` when `eval/` is excluded from production images).
- `scripts/deploy_gcp.ps1`: Replaced `^@^` env escaping (which `cmd.exe` mangled into a single `@CAUSECALL_MODE` variable) with `--env-vars-file`; invoked `gcloud.cmd` safely under `$ErrorActionPreference = "Stop"`; added private GCS bucket provisioning + `CAUSECALL_MAX_EVAL_MODEL_CALLS=0`.

### Committed in This Handoff (Not Yet Deployed to Cloud Run)
- `causecall/store.py`:
  - Fixed Firestore read-after-write transaction violation in `FirestoreStateStore.process_proposal_decision_cas` (`apr_lock.get(transaction=...)` and `mrk_lock.get(transaction=...)` now execute strictly before `transaction.set(...)` writes, which had caused HTTP `500` on proposal `approve`).
  - Fixed potential multi-doc read-after-write loop in `FirestoreStateStore.supersede_pending_proposals`.
- `causecall/auth.py`, `scripts/deploy_gcp.ps1`, `scripts/deploy_gcp.sh`:
  - Added `CAUSECALL_ALLOW_LOOPBACK_PROXY` gate permitting `http://localhost:<port>` and `http://127.0.0.1:<port>` origins in `validate_origin` / `validate_websocket_origin` **only** for restricted `--no-allow-unauthenticated` deployments accessed via `gcloud run services proxy`.
- `cloudbuild.yaml`, `scripts/deploy_gcp.ps1`, `scripts/deploy_gcp.sh`:
  - Parallelized `build-main` and `build-sandbox` (`waitFor: ['-']`) with `DOCKER_BUILDKIT=1` + `--cache-from ...:cache` inline caching.
  - Added `-SkipBuild` (`--skip-build`) and removed the direct raw `/healthz` `Invoke-WebRequest` probe when `-AllowUnauthenticated` is `$false`.
- `scripts/smoke_e2e.py`:
  - Added `_relax_loopback_cookies` for HTTPS-origin `Secure` cookies over `http://127.0.0.1:<port>` proxy, fallback to `/readyz` when Google Front End returns `404` on reserved `/healthz`, and `mode="visitor"` when `--access-code` is omitted.
- `tests/test_causecall_adversarial.py`:
  - Added `test_firestore_transaction_read_before_write_on_approval_and_loopback_proxy`.

---

## 5. Latest Validation & Test Results

- **Latest Targeted Regression Run (after final code/test edit, `CAUSECALL_ALLOW_PAID_EVAL=false`, `CAUSECALL_MAX_EVAL_MODEL_CALLS=0`):**
  - `pytest -q tests/test_causecall_adversarial.py -k "test_firestore_transaction_read_before_write_on_approval_and_loopback_proxy or test_public_visitor_isolation_and_fail_closed_hosted_firestore"` → **2 passed, 10 deselected in 0.87s**
  - `[scriptblock]::Create((Get-Content -Raw scripts/deploy_gcp.ps1))` → **PS1 syntax OK**
  - `bash -n scripts/deploy_gcp.sh` → **SH syntax OK (0)**
  - `python scripts/secret_license_scan.py` → **PASS** (`320` tracked files scanned, `9` allowlisted test canaries, `0` findings)
- **Prior Clean Baseline (`65ee7f5`, before Cloud Run fixes above):**
  - Root pytest (`--import-mode=importlib`): `325 passed in 181.14s`
  - Sandbox pytest (`transfers-demo-app`): `7 passed in 2.02s`
  - `evals/run_benchmarks.py`: `25/25` checks passed
- **Prior GitHub Actions CI (`f65a79f`, Run `47523887667`):** `completed / success` (`Python Tests & Secret/License Scan`, `Frontend Build & Audit`, and `Container Build & Vulnerability Scan` with Trivy `CRITICAL`).
- **Live `f65a79f` Staging `scripts/smoke_e2e.py` Probe (`http://127.0.0.1:18080`):** `13/14 PASS`, failing only at Step 13 (`proposal_approve_and_operation_receipts`, HTTP `500` due to the Firestore read-after-write bug fixed in this commit).

---

## 6. Currently Running Background Task

- **`8f0d2a54-39c1-4bba-8c6e-1a2c526e39a2/task-2298`** (`isDaemon: true`, started `2026-12-05T13:58:32Z`):
  `gcloud.cmd run services proxy causecall-staging --region=asia-south1 --project=causecall --port=18080`
  *(Note: kill and restart the proxy if it hits stale connection EOFs.)*

---

## 7. Authenticated Access Commands

```powershell
$env:PATH = "C:\Users\Admin\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin;$env:PATH"

# Recommended browser / Playwright / WebSocket tunnel (cloud-run-proxy 0.5.2 is installed):
gcloud.cmd run services proxy causecall-staging --region=asia-south1 --project=causecall --port=18080
# Open http://127.0.0.1:18080
```

Direct HTTP curl/httpx sanity check (does not carry WebSocket auth headers):
```powershell
$tok = gcloud.cmd auth print-identity-token
curl.exe -H "Authorization: Bearer $tok" https://causecall-staging-vwwtwgefpa-el.a.run.app/readyz
```

---

## 8. Remaining Steps for Codex

1. Verify GitHub Actions CI + Trivy scan passes on the new `feat/causecall-release` push (`gh run list --branch feat/causecall-release`).
2. Rebuild and redeploy restricted staging from the new commit SHA (`HEAD`) without starting local Docker:
   ```powershell
   $env:PATH = "C:\Users\Admin\AppData\Local\Google\Cloud SDK\google-cloud-sdk\bin;$env:PATH"
   $Sha = (git rev-parse HEAD).Trim()
   .\scripts\deploy_gcp.ps1 -ProjectId "causecall" -Region "asia-south1" -CloudLocation "global" -LiveLocation "asia-south1" -MainServiceName "causecall-staging" -SandboxServiceName "causecall-sandbox-staging" -EvidenceBucket "causecall-evidence-125491612693" -GitSha $Sha -AuthorizedInvokerMember "user:maheshmettireddy55@gmail.com" -SkipApiEnable
   ```
3. Record the new Cloud Build ID, immutable `sha256` image digests, and new Cloud Run revision names.
4. Restart a fresh `gcloud run services proxy causecall-staging --region=asia-south1 --project=causecall --port=18080` tunnel and run full deployed validation against the updated revision:
   - `scripts/smoke_e2e.py --base-url http://127.0.0.1:18080 --timeout 60` (verify `14/14 PASS`, especially proposal `approve` + `operations/{op_id}` readback!).
   - Verify Firestore persistence & idempotency durability **across Cloud Run instance/revision replacement** on both `causecall-staging` and `causecall-sandbox-staging`, plus cross-tenant `403`/`404` and visitor external-write `403`.
   - Verify `/api/incidents/{id}/report?export_gcs=true` writes redacted JSON into `gs://causecall-evidence-125491612693`.
   - Run Playwright browser QA (`scripts/run_browser_qa.py --base-url http://127.0.0.1:18080 --timeout-ms 15000 --out-dir evidence/screenshots`).
5. Update `README.md`, `evidence/RELEASE_VERDICT.md`, `evidence/test-results.json`, and PR `#1`, leaving manual Mumbai microphone/voice tests (`EN`/`HI`/`TE`/`Hinglish`/`Tenglish`, barge-in, on-screen approval) marked `PENDING_MANUAL` for the user before enabling public unauthenticated access or merging `main`.

---

## 9. Known Unresolved Blockers

1. **Stale Deployed Cloud Run Revision:** Live `causecall-staging-00003-87m` still runs `f65a79f` — proposal `approve` returns HTTP `500` and browser requests via `http://127.0.0.1:18080` return HTTP `403 Origin not allowed` until redeployed from the new commit SHA.
2. **`/healthz` Edge Reservation:** Google Front End intercepts `/healthz` with `404` HTML on `*.run.app`; use `/readyz` for HTTP health/readiness probes.
3. **Windows `cloud-run-proxy` DNS/Keepalive Flakiness:** Observed intermittent `dial tcp: lookup causecall-staging-vwwtwgefpa-el.a.run.app: no such host` and `unexpected EOF` HTTP `500` responses from `cloud-run-proxy` after ~15–20 minutes or under bursty Playwright load on this NAT64/IPv6 Windows host; restart proxy before E2E/Playwright runs.
4. **Pending Cloud Verifications:** Post-restart Firestore persistence, private GCS export (`gs://causecall-evidence-125491612693`), `14/14` deployed `smoke_e2e.py`, Playwright responsive QA on Cloud Run, and manual human voice/mic QA have not yet passed on the redeployed revision.
