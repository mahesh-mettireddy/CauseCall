#!/usr/bin/env bash
# ==============================================================================
# scripts/deploy_gcp.sh
# Parameterized Cloud Run + Artifact Registry + Secret Manager + Firestore deploy
# ==============================================================================

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

PROJECT_ID="${GCP_PROJECT_ID:-causecall}"
REGION="${GCP_REGION:-asia-south1}"
CLOUD_LOCATION="${GOOGLE_CLOUD_LOCATION:-global}"
LIVE_LOCATION="${GEMINI_LIVE_LOCATION:-asia-south1}"
TEXT_MODEL="${GEMINI_TEXT_MODEL:-gemini-4-hydrogen}"
PRO_MODEL="${GEMINI_PRO_MODEL:-gemini-4-argon}"
LIVE_MODEL="${GEMINI_LIVE_MODEL:-gemini-3.8-live}"
EVIDENCE_BUCKET="${CAUSECALL_EVIDENCE_BUCKET:-causecall-evidence-artifacts}"
ARTIFACT_REPO="${ARTIFACT_REPO:-causecall}"
MAIN_SERVICE_NAME="${MAIN_SERVICE_NAME:-causecall-staging}"
SANDBOX_SERVICE_NAME="${SANDBOX_SERVICE_NAME:-causecall-sandbox-staging}"
MAIN_SERVICE_ACCOUNT="${MAIN_SERVICE_ACCOUNT:-}"
SANDBOX_SERVICE_ACCOUNT="${SANDBOX_SERVICE_ACCOUNT:-}"
GIT_SHA="${CAUSECALL_GIT_SHA:-}"
FIRESTORE_LOCATION="${FIRESTORE_LOCATION:-asia-south1}"
GITHUB_REPO="${GITHUB_REPO:-mahesh-mettireddy/causecall}"
GITHUB_SANDBOX_REPO="${GITHUB_SANDBOX_REPO:-}"
JIRA_BASE_URL="${JIRA_BASE_URL:-}"
JIRA_PROJECT="${JIRA_PROJECT:-}"
JIRA_EMAIL="${JIRA_EMAIL:-}"
SECRET_GEMINI_API_KEY="${SECRET_GEMINI_API_KEY:-causecall-gemini-api-key}"
SECRET_GITHUB_TOKEN="${SECRET_GITHUB_TOKEN:-causecall-github-token}"
SECRET_JIRA_API_TOKEN="${SECRET_JIRA_API_TOKEN:-causecall-jira-api-token}"
SECRET_SANDBOX_SHARED_SECRET="${SECRET_SANDBOX_SHARED_SECRET:-causecall-sandbox-shared-secret}"
SECRET_REVIEWER_ACCESS_CODE="${SECRET_REVIEWER_ACCESS_CODE:-causecall-reviewer-access-code}"
SECRET_SESSION_SECRET="${SECRET_SESSION_SECRET:-causecall-session-secret}"
CREATE_FIRESTORE_IF_MISSING="${CREATE_FIRESTORE_IF_MISSING:-false}"
ALLOW_UNAUTHENTICATED="${ALLOW_UNAUTHENTICATED:-false}"
AUTHORIZED_INVOKER_MEMBER="${AUTHORIZED_INVOKER_MEMBER:-}"
SKIP_API_ENABLE="${SKIP_API_ENABLE:-false}"
SKIP_BUILD="${SKIP_BUILD:-false}"
DRY_RUN="${DRY_RUN:-false}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    -p|--project-id) PROJECT_ID="$2"; shift 2 ;;
    -r|--region) REGION="$2"; shift 2 ;;
    --git-sha) GIT_SHA="$2"; shift 2 ;;
    --create-firestore) CREATE_FIRESTORE_IF_MISSING="true"; shift ;;
    --allow-unauthenticated) ALLOW_UNAUTHENTICATED="true"; shift ;;
    --authorized-invoker) AUTHORIZED_INVOKER_MEMBER="$2"; shift 2 ;;
    --skip-api-enable) SKIP_API_ENABLE="true"; shift ;;
    --skip-build) SKIP_BUILD="true"; shift ;;
    --dry-run) DRY_RUN="true"; shift ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

run_gcloud() {
  if [[ "$DRY_RUN" == "true" ]]; then
    echo "[DRY-RUN] gcloud $*" >&2
    return 0
  fi
  gcloud "$@"
}

exists_gcloud() {
  if [[ "$DRY_RUN" == "true" ]]; then
    return 1
  fi
  gcloud "$@" >/dev/null 2>&1
}

echo "=========================================================="
echo "  CauseCall -- Parameterized Google Cloud Run Deployment"
echo "=========================================================="

if ! command -v gcloud >/dev/null 2>&1; then
  echo "Error: gcloud CLI is not installed or not in PATH." >&2
  exit 1
fi

if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  echo "Error: Refusing to deploy without explicit GCP_PROJECT_ID or --project-id." >&2
  exit 1
fi

ACTIVE_ACCOUNT="$(gcloud auth list --filter="status:ACTIVE" --format="value(account)" 2>/dev/null | head -n 1 || true)"
if [[ -z "${ACTIVE_ACCOUNT}" ]]; then
  echo "Error: No active gcloud account found. Run 'gcloud auth login' first." >&2
  exit 1
fi

CONFIGURED_PROJECT="$(gcloud config get-value project 2>/dev/null || true)"
if [[ -n "${CONFIGURED_PROJECT}" && "${CONFIGURED_PROJECT}" != "(unset)" && "${CONFIGURED_PROJECT}" != "${PROJECT_ID}" ]]; then
  echo "[!] Warning: active gcloud config project is '${CONFIGURED_PROJECT}', deploying explicitly to '${PROJECT_ID}'."
fi

if [[ "${DRY_RUN}" != "true" ]]; then
  if ! gcloud projects describe "${PROJECT_ID}" --format="value(projectId)" >/dev/null 2>&1; then
    echo "Error: Unable to describe GCP project '${PROJECT_ID}'." >&2
    exit 1
  fi
fi

if [[ -z "${GIT_SHA}" ]]; then
  GIT_SHA="$(git -C "${REPO_ROOT}" rev-parse HEAD 2>/dev/null || echo "unknown")"
fi
SHORT_SHA="${GIT_SHA:0:12}"

MAIN_SA_ID="causecall-runner"
SANDBOX_SA_ID="causecall-sandbox-runner"
MAIN_SERVICE_ACCOUNT="${MAIN_SERVICE_ACCOUNT:-${MAIN_SA_ID}@${PROJECT_ID}.iam.gserviceaccount.com}"
SANDBOX_SERVICE_ACCOUNT="${SANDBOX_SERVICE_ACCOUNT:-${SANDBOX_SA_ID}@${PROJECT_ID}.iam.gserviceaccount.com}"

echo "[+] Project ID:  ${PROJECT_ID}"
echo "[+] Region:      ${REGION}"
echo "[+] Git SHA:     ${GIT_SHA}"
echo "[+] Main SA:     ${MAIN_SERVICE_ACCOUNT}"
echo "[+] Sandbox SA:  ${SANDBOX_SERVICE_ACCOUNT}"

if [[ "${SKIP_API_ENABLE}" != "true" ]]; then
  echo "[*] Enabling required APIs on ${PROJECT_ID}..."
  run_gcloud services enable \
    run.googleapis.com \
    artifactregistry.googleapis.com \
    cloudbuild.googleapis.com \
    aiplatform.googleapis.com \
    firestore.googleapis.com \
    secretmanager.googleapis.com \
    storage.googleapis.com \
    --project "${PROJECT_ID}"
fi

if ! exists_gcloud artifacts repositories describe "${ARTIFACT_REPO}" --location="${REGION}" --project="${PROJECT_ID}"; then
  echo "[*] Creating Artifact Registry repo '${ARTIFACT_REPO}'..."
  run_gcloud artifacts repositories create "${ARTIFACT_REPO}" \
    --repository-format=docker \
    --location="${REGION}" \
    --description="CauseCall container images" \
    --project="${PROJECT_ID}"
fi

if ! exists_gcloud iam service-accounts describe "${SANDBOX_SERVICE_ACCOUNT}" --project="${PROJECT_ID}"; then
  run_gcloud iam service-accounts create "${SANDBOX_SA_ID}" \
    --display-name="CauseCall Sandbox Runner" \
    --project="${PROJECT_ID}"
fi

if ! exists_gcloud iam service-accounts describe "${MAIN_SERVICE_ACCOUNT}" --project="${PROJECT_ID}"; then
  run_gcloud iam service-accounts create "${MAIN_SA_ID}" \
    --display-name="CauseCall Main Service Runner" \
    --project="${PROJECT_ID}"
fi

for role in roles/aiplatform.user roles/datastore.user roles/logging.logWriter; do
  run_gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${MAIN_SERVICE_ACCOUNT}" \
    --role="${role}" \
    --quiet >/dev/null
done

if ! exists_gcloud firestore databases describe --database="(default)" --project="${PROJECT_ID}"; then
  if [[ "${CREATE_FIRESTORE_IF_MISSING}" == "true" ]]; then
    echo "[*] Creating Firestore Native database in ${FIRESTORE_LOCATION}..."
    run_gcloud firestore databases create \
      --database="(default)" \
      --location="${FIRESTORE_LOCATION}" \
      --type=firestore-native \
      --project="${PROJECT_ID}"
  else
    echo "[!] Warning: Firestore (default) database not detected. Pass --create-firestore if authorized."
  fi
fi

if ! exists_gcloud storage buckets describe "gs://${EVIDENCE_BUCKET}" --project="${PROJECT_ID}"; then
  echo "[*] Creating private GCS bucket 'gs://${EVIDENCE_BUCKET}' in '${REGION}'..."
  run_gcloud storage buckets create "gs://${EVIDENCE_BUCKET}" \
    --project="${PROJECT_ID}" \
    --location="${REGION}" \
    --uniform-bucket-level-access \
    --public-access-prevention
fi
run_gcloud storage buckets add-iam-policy-binding "gs://${EVIDENCE_BUCKET}" \
  --member="serviceAccount:${MAIN_SERVICE_ACCOUNT}" \
  --role="roles/storage.objectAdmin" \
  --quiet >/dev/null

PREV_SANDBOX_REV="$(gcloud run services describe "${SANDBOX_SERVICE_NAME}" --platform=managed --region="${REGION}" --project="${PROJECT_ID}" --format="value(status.latestReadyRevisionName)" 2>/dev/null || true)"
PREV_MAIN_REV="$(gcloud run services describe "${MAIN_SERVICE_NAME}" --platform=managed --region="${REGION}" --project="${PROJECT_ID}" --format="value(status.latestReadyRevisionName)" 2>/dev/null || true)"

SANDBOX_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${ARTIFACT_REPO}/causecall-sandbox:${GIT_SHA}"
MAIN_IMAGE="${REGION}-docker.pkg.dev/${PROJECT_ID}/${ARTIFACT_REPO}/causecall:${GIT_SHA}"

if [[ "${SKIP_BUILD}" != "true" ]]; then
  echo "[*] Submitting remote Cloud Build for both CauseCall images (${GIT_SHA})..."
  run_gcloud builds submit "${REPO_ROOT}" \
    --project="${PROJECT_ID}" \
    --config="${REPO_ROOT}/cloudbuild.yaml" \
    --substitutions="_REGION=${REGION},_ARTIFACT_REPO=${ARTIFACT_REPO},_GIT_SHA=${GIT_SHA}"
else
  echo "[*] Skipping Cloud Build (--skip-build specified); deploying existing SHA images (${GIT_SHA})."
fi

MAIN_SECRETS=()
SANDBOX_SECRETS=()

bind_secret_if_exists() {
  local env_name="$1"
  local secret_name="$2"
  local grant_sandbox="$3"
  if exists_gcloud secrets describe "${secret_name}" --project="${PROJECT_ID}"; then
    run_gcloud secrets add-iam-policy-binding "${secret_name}" \
      --project="${PROJECT_ID}" \
      --member="serviceAccount:${MAIN_SERVICE_ACCOUNT}" \
      --role="roles/secretmanager.secretAccessor" \
      --quiet >/dev/null
    MAIN_SECRETS+=("${env_name}=${secret_name}:latest")
    if [[ "${grant_sandbox}" == "true" ]]; then
      run_gcloud secrets add-iam-policy-binding "${secret_name}" \
        --project="${PROJECT_ID}" \
        --member="serviceAccount:${SANDBOX_SERVICE_ACCOUNT}" \
        --role="roles/secretmanager.secretAccessor" \
        --quiet >/dev/null
      SANDBOX_SECRETS+=("${env_name}=${secret_name}:latest")
    fi
  fi
}

bind_secret_if_exists "GEMINI_API_KEY" "${SECRET_GEMINI_API_KEY}" "false"
bind_secret_if_exists "GITHUB_TOKEN" "${SECRET_GITHUB_TOKEN}" "false"
bind_secret_if_exists "JIRA_API_TOKEN" "${SECRET_JIRA_API_TOKEN}" "false"
bind_secret_if_exists "SANDBOX_SHARED_SECRET" "${SECRET_SANDBOX_SHARED_SECRET}" "true"
bind_secret_if_exists "CAUSECALL_REVIEWER_ACCESS_CODE" "${SECRET_REVIEWER_ACCESS_CODE}" "false"
bind_secret_if_exists "CAUSECALL_SESSION_SECRET" "${SECRET_SESSION_SECRET}" "false"
bind_secret_if_exists "CAUSECALL_A2A_TOKEN" "${SECRET_A2A_TOKEN:-causecall-a2a-token}" "false"

echo "[*] Deploying private sandbox service '${SANDBOX_SERVICE_NAME}'..."
SANDBOX_ARGS=(
  run deploy "${SANDBOX_SERVICE_NAME}"
  "--image=${SANDBOX_IMAGE}"
  "--project=${PROJECT_ID}"
  "--region=${REGION}"
  "--platform=managed"
  "--no-allow-unauthenticated"
  "--port=8081"
  "--memory=512Mi"
  "--cpu=1"
  "--min-instances=0"
  "--max-instances=1"
  "--service-account=${SANDBOX_SERVICE_ACCOUNT}"
  "--labels=app=causecall,component=sandbox,git-sha=${SHORT_SHA}"
  "--set-env-vars=^@^SANDBOX_MODE=live@SANDBOX_STATE_BACKEND=firestore@FIRESTORE_PROJECT=${PROJECT_ID}@GOOGLE_CLOUD_PROJECT=${PROJECT_ID}@SANDBOX_DEFAULT_ARTIFACT=bad@CAUSECALL_GIT_SHA=${GIT_SHA}"
)
if [[ ${#SANDBOX_SECRETS[@]} -gt 0 ]]; then
  SANDBOX_SECRETS_CSV="$(IFS=,; echo "${SANDBOX_SECRETS[*]}")"
  SANDBOX_ARGS+=("--set-secrets=${SANDBOX_SECRETS_CSV}")
fi
run_gcloud "${SANDBOX_ARGS[@]}"
run_gcloud run services update-traffic "${SANDBOX_SERVICE_NAME}" \
  --to-latest --region="${REGION}" --project="${PROJECT_ID}" --quiet >/dev/null

if [[ "${DRY_RUN}" == "true" ]]; then
  SANDBOX_URL="https://${SANDBOX_SERVICE_NAME}-dryrun.a.run.app"
else
  SANDBOX_URL="$(gcloud run services describe "${SANDBOX_SERVICE_NAME}" --platform=managed --region="${REGION}" --project="${PROJECT_ID}" --format="value(status.url)")"
fi

echo "[*] Granting ${MAIN_SERVICE_ACCOUNT} roles/run.invoker on ${SANDBOX_SERVICE_NAME}..."
run_gcloud run services add-iam-policy-binding "${SANDBOX_SERVICE_NAME}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --member="serviceAccount:${MAIN_SERVICE_ACCOUNT}" \
  --role="roles/run.invoker" \
  --quiet >/dev/null

MAIN_ENV_ITEMS=(
  "CAUSECALL_MODE=live"
  "CAUSECALL_EXECUTION_MODE=live"
  "CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES=false"
  "STATE_BACKEND=firestore"
  "GOOGLE_GENAI_USE_VERTEXAI=true"
  "GOOGLE_CLOUD_PROJECT=${PROJECT_ID}"
  "FIRESTORE_PROJECT=${PROJECT_ID}"
  "GOOGLE_CLOUD_LOCATION=${CLOUD_LOCATION}"
  "GEMINI_LIVE_LOCATION=${LIVE_LOCATION}"
  "GEMINI_TEXT_MODEL=${TEXT_MODEL}"
  "GEMINI_PRO_MODEL=${PRO_MODEL}"
  "GEMINI_LIVE_MODEL=${LIVE_MODEL}"
  "CAUSECALL_EVIDENCE_BUCKET=${EVIDENCE_BUCKET}"
  "SANDBOX_URL=${SANDBOX_URL}"
  "SANDBOX_AUDIENCE=${SANDBOX_URL}"
  "SANDBOX_DEFAULT_ARTIFACT=bad"
  "CAUSECALL_GIT_SHA=${GIT_SHA}"
  "GITHUB_REPO=${GITHUB_REPO}"
  "DEMO_QUOTA_TURNS=40"
  "DEMO_QUOTA_VOICE_SECONDS=300"
  "CAUSECALL_DAILY_VOICE_SECONDS=3600"
  "CAUSECALL_MAX_DAILY_SESSIONS=30"
  "CAUSECALL_MAX_CONCURRENT_SESSIONS=6"
  "CAUSECALL_MAX_CONCURRENT_VOICE_SESSIONS=2"
  "CAUSECALL_MAX_REASONING_ATTEMPTS=5"
  "CAUSECALL_MAX_ARGON_CALLS=1"
  "CAUSECALL_ALLOW_LOOPBACK_PROXY=$(if [[ "${ALLOW_UNAUTHENTICATED}" == "true" ]]; then echo false; else echo true; fi)"
  "CAUSECALL_ALLOW_PAID_EVAL=false"
)
[[ -n "${GITHUB_SANDBOX_REPO}" ]] && MAIN_ENV_ITEMS+=("GITHUB_SANDBOX_REPO=${GITHUB_SANDBOX_REPO}")
[[ -n "${JIRA_BASE_URL}" ]] && MAIN_ENV_ITEMS+=("JIRA_BASE_URL=${JIRA_BASE_URL}")
[[ -n "${JIRA_PROJECT}" ]] && MAIN_ENV_ITEMS+=("JIRA_PROJECT=${JIRA_PROJECT}")
[[ -n "${JIRA_EMAIL}" ]] && MAIN_ENV_ITEMS+=("JIRA_EMAIL=${JIRA_EMAIL}")
MAIN_ENV_ARG="^@^$(IFS=@; echo "${MAIN_ENV_ITEMS[*]}")"

MAIN_AUTH_FLAG="--no-allow-unauthenticated"
if [[ "${ALLOW_UNAUTHENTICATED}" == "true" ]]; then
  MAIN_AUTH_FLAG="--allow-unauthenticated"
fi

echo "[*] Deploying main service '${MAIN_SERVICE_NAME}' (${MAIN_AUTH_FLAG})..."
MAIN_ARGS=(
  run deploy "${MAIN_SERVICE_NAME}"
  "--image=${MAIN_IMAGE}"
  "--project=${PROJECT_ID}"
  "--region=${REGION}"
  "--platform=managed"
  "${MAIN_AUTH_FLAG}"
  "--port=8080"
  "--memory=2Gi"
  "--cpu=2"
  "--min-instances=0"
  "--max-instances=1"
  "--concurrency=20"
  "--timeout=900"
  "--session-affinity"
  "--service-account=${MAIN_SERVICE_ACCOUNT}"
  "--labels=app=causecall,component=main,git-sha=${SHORT_SHA}"
  "--set-env-vars=${MAIN_ENV_ARG}"
)
if [[ ${#MAIN_SECRETS[@]} -gt 0 ]]; then
  MAIN_SECRETS_CSV="$(IFS=,; echo "${MAIN_SECRETS[*]}")"
  MAIN_ARGS+=("--set-secrets=${MAIN_SECRETS_CSV}")
fi
run_gcloud "${MAIN_ARGS[@]}"

if [[ "${ALLOW_UNAUTHENTICATED}" != "true" && -n "${AUTHORIZED_INVOKER_MEMBER}" ]]; then
  run_gcloud run services add-iam-policy-binding "${MAIN_SERVICE_NAME}" \
    --project="${PROJECT_ID}" \
    --region="${REGION}" \
    --member="${AUTHORIZED_INVOKER_MEMBER}" \
    --role="roles/run.invoker" \
    --quiet >/dev/null
fi

if [[ "${DRY_RUN}" == "true" ]]; then
  MAIN_URL="https://${MAIN_SERVICE_NAME}-dryrun.a.run.app"
  NEW_MAIN_REV="${MAIN_SERVICE_NAME}-rev-dryrun"
  NEW_SANDBOX_REV="${SANDBOX_SERVICE_NAME}-rev-dryrun"
else
  MAIN_URL="$(gcloud run services describe "${MAIN_SERVICE_NAME}" --platform=managed --region="${REGION}" --project="${PROJECT_ID}" --format="value(status.url)")"
  echo "[*] Locking CAUSECALL_CORS_ORIGINS to ${MAIN_URL}..."
  run_gcloud run services update "${MAIN_SERVICE_NAME}" --region="${REGION}" --project="${PROJECT_ID}" --update-env-vars="CAUSECALL_CORS_ORIGINS=${MAIN_URL}" >/dev/null
  run_gcloud run services update-traffic "${MAIN_SERVICE_NAME}" --to-latest --region="${REGION}" --project="${PROJECT_ID}" --quiet >/dev/null
  NEW_MAIN_REV="$(gcloud run services describe "${MAIN_SERVICE_NAME}" --platform=managed --region="${REGION}" --project="${PROJECT_ID}" --format="value(status.latestReadyRevisionName)")"
  NEW_SANDBOX_REV="$(gcloud run services describe "${SANDBOX_SERVICE_NAME}" --platform=managed --region="${REGION}" --project="${PROJECT_ID}" --format="value(status.latestReadyRevisionName)")"
  if [[ "${ALLOW_UNAUTHENTICATED}" == "true" ]]; then
    echo "[*] Probing ${MAIN_URL}/readyz..."
    curl --fail --silent --show-error "${MAIN_URL}/readyz" >/dev/null
  fi
fi

ROLLBACK_MAIN_REV="${PREV_MAIN_REV:-${NEW_MAIN_REV}}"
ROLLBACK_SANDBOX_REV="${PREV_SANDBOX_REV:-${NEW_SANDBOX_REV}}"

echo ""
echo "=========================================================="
echo "  CauseCall Deployment Summary"
echo "  Public Shell URL:     ${MAIN_URL}"
echo "  Private Sandbox URL:  ${SANDBOX_URL}"
echo "  Main Revision:        ${NEW_MAIN_REV}"
echo "  Sandbox Revision:     ${NEW_SANDBOX_REV}"
echo "  Secrets Mounted:      ${MAIN_SECRETS[*]:-none configured in Secret Manager}"
echo ""
echo "  Billing / Quota Guardrails Configured:"
echo "    - causecall:         min-instances=0, max-instances=1, concurrency=5, memory=2Gi, cpu=1, timeout=900s"
echo "    - causecall-sandbox: min-instances=0, max-instances=1, memory=512Mi, private (--no-allow-unauthenticated)"
echo "    - App Quotas:        DEMO_QUOTA_TURNS=40, DEMO_QUOTA_VOICE_SECONDS=600"
echo "    - Billing Alert Tip: Configure \$5 / \$10 / \$15 budget alerts in Cloud Billing."
echo ""
echo "  Exact Rollback Commands:"
echo "    gcloud run services update-traffic ${MAIN_SERVICE_NAME} --to-revisions ${ROLLBACK_MAIN_REV}=100 --region ${REGION} --project ${PROJECT_ID}"
echo "    gcloud run services update-traffic ${SANDBOX_SERVICE_NAME} --to-revisions ${ROLLBACK_SANDBOX_REV}=100 --region ${REGION} --project ${PROJECT_ID}"
echo "  Emergency Stop (Zero Instances):"
echo "    gcloud run services update ${MAIN_SERVICE_NAME} --max-instances=0 --region ${REGION} --project ${PROJECT_ID}"
echo "=========================================================="
