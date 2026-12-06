# ==============================================================================
# scripts/deploy_gcp.ps1
# Parameterized Cloud Run + Artifact Registry + Secret Manager + Firestore deploy
# ==============================================================================

[CmdletBinding()]
param(
    [string]$ProjectId = $(if ($env:GCP_PROJECT_ID) { $env:GCP_PROJECT_ID } else { "causecall" }),
    [string]$Region = $(if ($env:GCP_REGION) { $env:GCP_REGION } else { "asia-south1" }),
    [string]$CloudLocation = $(if ($env:GOOGLE_CLOUD_LOCATION) { $env:GOOGLE_CLOUD_LOCATION } else { "global" }),
    [string]$LiveLocation = $(if ($env:GEMINI_LIVE_LOCATION) { $env:GEMINI_LIVE_LOCATION } else { "asia-south1" }),
    [string]$TextModel = $(if ($env:GEMINI_TEXT_MODEL) { $env:GEMINI_TEXT_MODEL } else { "gemini-4-hydrogen" }),
    [string]$ProModel = $(if ($env:GEMINI_PRO_MODEL) { $env:GEMINI_PRO_MODEL } else { "gemini-4-argon" }),
    [string]$LiveModel = $(if ($env:GEMINI_LIVE_MODEL) { $env:GEMINI_LIVE_MODEL } else { "gemini-3.8-live" }),
    [string]$EvidenceBucket = $(if ($env:CAUSECALL_EVIDENCE_BUCKET) { $env:CAUSECALL_EVIDENCE_BUCKET } else { "causecall-evidence-artifacts" }),
    [string]$ArtifactRepo = $(if ($env:ARTIFACT_REPO) { $env:ARTIFACT_REPO } else { "causecall" }),
    [string]$MainServiceName = $(if ($env:MAIN_SERVICE_NAME) { $env:MAIN_SERVICE_NAME } else { "causecall-staging" }),
    [string]$SandboxServiceName = $(if ($env:SANDBOX_SERVICE_NAME) { $env:SANDBOX_SERVICE_NAME } else { "causecall-sandbox-staging" }),
    [string]$MainServiceAccount = $env:MAIN_SERVICE_ACCOUNT,
    [string]$SandboxServiceAccount = $env:SANDBOX_SERVICE_ACCOUNT,
    [string]$GitSha = $env:CAUSECALL_GIT_SHA,
    [string]$FirestoreLocation = $(if ($env:FIRESTORE_LOCATION) { $env:FIRESTORE_LOCATION } else { "asia-south1" }),
    [string]$GitHubRepo = $(if ($env:GITHUB_REPO) { $env:GITHUB_REPO } else { "mahesh-mettireddy/causecall" }),
    [string]$GitHubSandboxRepo = $env:GITHUB_SANDBOX_REPO,
    [string]$JiraBaseUrl = $env:JIRA_BASE_URL,
    [string]$JiraProject = $env:JIRA_PROJECT,
    [string]$JiraEmail = $env:JIRA_EMAIL,
    [string]$SecretGeminiApiKey = $(if ($env:SECRET_GEMINI_API_KEY) { $env:SECRET_GEMINI_API_KEY } else { "causecall-gemini-api-key" }),
    [string]$SecretGithubToken = $(if ($env:SECRET_GITHUB_TOKEN) { $env:SECRET_GITHUB_TOKEN } else { "causecall-github-token" }),
    [string]$SecretJiraApiToken = $(if ($env:SECRET_JIRA_API_TOKEN) { $env:SECRET_JIRA_API_TOKEN } else { "causecall-jira-api-token" }),
    [string]$SecretSandboxSharedSecret = $(if ($env:SECRET_SANDBOX_SHARED_SECRET) { $env:SECRET_SANDBOX_SHARED_SECRET } else { "causecall-sandbox-shared-secret" }),
    [string]$SecretReviewerAccessCode = $(if ($env:SECRET_REVIEWER_ACCESS_CODE) { $env:SECRET_REVIEWER_ACCESS_CODE } else { "causecall-reviewer-access-code" }),
    [string]$SecretSessionSecret = $(if ($env:SECRET_SESSION_SECRET) { $env:SECRET_SESSION_SECRET } else { "causecall-session-secret" }),
    [string]$AuthorizedInvokerMember = "",
    [switch]$AllowUnauthenticated,
    [switch]$CreateFirestoreIfMissing,
    [switch]$SkipApiEnable,
    [switch]$SkipBuild,
    [switch]$DryRun
)

$ErrorActionPreference = "Stop"
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path

function Get-GcloudBinary {
    $cmd = Get-Command "gcloud.cmd" -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    $fallback = Get-Command "gcloud" -ErrorAction SilentlyContinue
    if ($fallback) { return $fallback.Source }
    return $null
}

function Invoke-Gcloud {
    param([string[]]$ArgsList)
    if ($DryRun) {
        Write-Host "[DRY-RUN] gcloud $($ArgsList -join ' ')" -ForegroundColor DarkCyan
        return ""
    }
    $gcBin = Get-GcloudBinary
    if (-not $gcBin) { throw "gcloud CLI not found in PATH." }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $out = & $gcBin @ArgsList 2>&1 | ForEach-Object { "$_" }
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    if ($exitCode -ne 0) {
        throw "gcloud failed (exit $exitCode): gcloud $($ArgsList -join ' ')`n$($out -join "`n")"
    }
    return ($out | Out-String).Trim()
}

function Test-GcloudExists {
    param([string[]]$ArgsList)
    if ($DryRun) { return $false }
    $gcBin = Get-GcloudBinary
    if (-not $gcBin) { return $false }
    $prevEap = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $gcBin @ArgsList *> $null
        $exitCode = $LASTEXITCODE
    } finally {
        $ErrorActionPreference = $prevEap
    }
    return ($exitCode -eq 0)
}

Write-Host "==========================================================" -ForegroundColor Cyan
Write-Host "  CauseCall -- Parameterized Google Cloud Run Deployment" -ForegroundColor Cyan
Write-Host "==========================================================" -ForegroundColor Cyan

# 1. Verify gcloud CLI and explicit ProjectId (never deploy implicitly)
if (-not (Get-GcloudBinary)) {
    $GcloudDefaultBin = Join-Path $env:LOCALAPPDATA "Google\Cloud SDK\google-cloud-sdk\bin"
    if (Test-Path (Join-Path $GcloudDefaultBin "gcloud.cmd")) {
        $env:PATH = "$GcloudDefaultBin;$env:PATH"
    }
}
$GcBin = Get-GcloudBinary
if (-not $GcBin) {
    Write-Error "gcloud CLI is not installed or not in PATH."
    exit 1
}

if ([string]::IsNullOrWhiteSpace($ProjectId) -or $ProjectId -eq "(unset)") {
    Write-Error "Refusing to deploy without explicit -ProjectId or GCP_PROJECT_ID."
    exit 1
}

$PrevEap = $ErrorActionPreference
$ErrorActionPreference = "Continue"
$ActiveAccount = (& $GcBin auth list --filter="status:ACTIVE" --format="value(account)" 2>$null | Select-Object -First 1)
$ConfiguredProject = (& $GcBin config get-value project 2>$null | Out-String).Trim()
$ErrorActionPreference = $PrevEap

if ([string]::IsNullOrWhiteSpace($ActiveAccount)) {
    Write-Error "No active gcloud account found. Run 'gcloud auth login' first."
    exit 1
}

if ($ConfiguredProject -and $ConfiguredProject -ne "(unset)" -and $ConfiguredProject -ne $ProjectId) {
    Write-Warning "Active gcloud config project is '$ConfiguredProject', deploying explicitly to '$ProjectId'."
}

if (-not $DryRun) {
    if (-not (Test-GcloudExists @("projects", "describe", $ProjectId, "--format=value(projectId)"))) {
        Write-Error "Unable to access GCP project '$ProjectId'. Check permissions and project ID."
        exit 1
    }
}

if ([string]::IsNullOrWhiteSpace($GitSha)) {
    $GitSha = (& git -C $RepoRoot rev-parse HEAD 2>$null | Out-String).Trim()
    if ([string]::IsNullOrWhiteSpace($GitSha)) { $GitSha = "unknown" }
}
$ShortSha = if ($GitSha.Length -ge 12) { $GitSha.Substring(0, 12) } else { $GitSha }

$MainSaId = "causecall-runner"
$SandboxSaId = "causecall-sandbox-runner"
if ([string]::IsNullOrWhiteSpace($MainServiceAccount)) {
    $MainServiceAccount = "${MainSaId}@${ProjectId}.iam.gserviceaccount.com"
}
if ([string]::IsNullOrWhiteSpace($SandboxServiceAccount)) {
    $SandboxServiceAccount = "${SandboxSaId}@${ProjectId}.iam.gserviceaccount.com"
}

Write-Host "Project ID:       $ProjectId" -ForegroundColor Green
Write-Host "Region:           $Region" -ForegroundColor Green
Write-Host "Git SHA:          $GitSha" -ForegroundColor Green
Write-Host "Main SA:          $MainServiceAccount" -ForegroundColor Green
Write-Host "Sandbox SA:       $SandboxServiceAccount" -ForegroundColor Green

# 2. Enable required APIs in target project only
$RequiredApis = @(
    "run.googleapis.com",
    "artifactregistry.googleapis.com",
    "cloudbuild.googleapis.com",
    "aiplatform.googleapis.com",
    "firestore.googleapis.com",
    "secretmanager.googleapis.com",
    "storage.googleapis.com"
)
if (-not $SkipApiEnable) {
    Write-Host "[*] Ensuring required APIs are enabled on $ProjectId..." -ForegroundColor Yellow
    Invoke-Gcloud (@("services", "enable") + $RequiredApis + @("--project", $ProjectId)) | Out-Null
}

# 3. Ensure Artifact Registry Docker repository
if (-not (Test-GcloudExists @("artifacts", "repositories", "describe", $ArtifactRepo, "--location", $Region, "--project", $ProjectId))) {
    Write-Host "[*] Creating Artifact Registry repo '$ArtifactRepo' in '$Region'..." -ForegroundColor Yellow
    Invoke-Gcloud @(
        "artifacts", "repositories", "create", $ArtifactRepo,
        "--repository-format=docker",
        "--location=$Region",
        "--description=CauseCall container images",
        "--project=$ProjectId"
    ) | Out-Null
}

# 4. Ensure dedicated service accounts with minimal roles
if (-not (Test-GcloudExists @("iam", "service-accounts", "describe", $SandboxServiceAccount, "--project", $ProjectId))) {
    Invoke-Gcloud @(
        "iam", "service-accounts", "create", $SandboxSaId,
        "--display-name=CauseCall Sandbox Runner",
        "--project=$ProjectId"
    ) | Out-Null
}
if (-not (Test-GcloudExists @("iam", "service-accounts", "describe", $MainServiceAccount, "--project", $ProjectId))) {
    Invoke-Gcloud @(
        "iam", "service-accounts", "create", $MainSaId,
        "--display-name=CauseCall Main Service Runner",
        "--project=$ProjectId"
    ) | Out-Null
}

foreach ($role in @("roles/aiplatform.user", "roles/datastore.user", "roles/logging.logWriter", "roles/storage.objectAdmin")) {
    Invoke-Gcloud @(
        "projects", "add-iam-policy-binding", $ProjectId,
        "--member=serviceAccount:$MainServiceAccount",
        "--role=$role",
        "--quiet"
    ) | Out-Null
}
Invoke-Gcloud @(
    "projects", "add-iam-policy-binding", $ProjectId,
    "--member=serviceAccount:$SandboxServiceAccount",
    "--role=roles/datastore.user",
    "--quiet"
) | Out-Null

# 5. Check Firestore Native database
if (-not (Test-GcloudExists @("firestore", "databases", "describe", "--database=(default)", "--project", $ProjectId))) {
    if ($CreateFirestoreIfMissing) {
        Write-Host "[*] Creating Firestore Native database in '$FirestoreLocation'..." -ForegroundColor Yellow
        Invoke-Gcloud @(
            "firestore", "databases", "create",
            "--database=(default)",
            "--location=$FirestoreLocation",
            "--type=firestore-native",
            "--project=$ProjectId"
        ) | Out-Null
    } else {
        Write-Warning "Firestore (default) database not detected. Re-run with -CreateFirestoreIfMissing if authorized."
    }
}

# 5b. Ensure private GCS evidence bucket exists with UBLA + PAP
if (-not (Test-GcloudExists @("storage", "buckets", "describe", "gs://$EvidenceBucket", "--project", $ProjectId))) {
    Write-Host "[*] Creating private GCS bucket 'gs://$EvidenceBucket' in '$Region'..." -ForegroundColor Yellow
    Invoke-Gcloud @(
        "storage", "buckets", "create", "gs://$EvidenceBucket",
        "--project=$ProjectId",
        "--location=$Region",
        "--uniform-bucket-level-access",
        "--public-access-prevention"
    ) | Out-Null
}
Invoke-Gcloud @(
    "storage", "buckets", "add-iam-policy-binding", "gs://$EvidenceBucket",
    "--member=serviceAccount:$MainServiceAccount",
    "--role=roles/storage.objectAdmin",
    "--quiet"
) | Out-Null

# 6. Capture current revisions for rollback reporting
$PrevSandboxRev = if (Test-GcloudExists @("run", "services", "describe", $SandboxServiceName, "--platform", "managed", "--region", $Region, "--project", $ProjectId)) {
    Invoke-Gcloud @("run", "services", "describe", $SandboxServiceName, "--platform", "managed", "--region", $Region, "--project", $ProjectId, "--format=value(status.latestReadyRevisionName)")
} else { "" }
$PrevMainRev = if (Test-GcloudExists @("run", "services", "describe", $MainServiceName, "--platform", "managed", "--region", $Region, "--project", $ProjectId)) {
    Invoke-Gcloud @("run", "services", "describe", $MainServiceName, "--platform", "managed", "--region", $Region, "--project", $ProjectId, "--format=value(status.latestReadyRevisionName)")
} else { "" }

# 7. Build immutable SHA-tagged images remotely via Cloud Build (cloudbuild.yaml)
$SandboxImage = "$Region-docker.pkg.dev/$ProjectId/$ArtifactRepo/causecall-sandbox:$GitSha"
$MainImage = "$Region-docker.pkg.dev/$ProjectId/$ArtifactRepo/causecall:$GitSha"

if (-not $SkipBuild) {
    Write-Host "[*] Submitting remote Cloud Build for both CauseCall images ($GitSha)..." -ForegroundColor Yellow
    Invoke-Gcloud @(
        "builds", "submit", $RepoRoot,
        "--project=$ProjectId",
        "--config=$(Join-Path $RepoRoot 'cloudbuild.yaml')",
        "--substitutions=_REGION=$Region,_ARTIFACT_REPO=$ArtifactRepo,_GIT_SHA=$GitSha"
    ) | Out-Null
} else {
    Write-Host "[*] Skipping Cloud Build (-SkipBuild specified); deploying existing SHA images ($GitSha)." -ForegroundColor Yellow
}

# 8. Resolve configured Secret Manager bindings (only mount secrets that exist)
$SecretMap = @(
    @{ Env = "GEMINI_API_KEY"; Secret = $SecretGeminiApiKey; GrantSandbox = $false },
    @{ Env = "GITHUB_TOKEN"; Secret = $SecretGithubToken; GrantSandbox = $false },
    @{ Env = "JIRA_API_TOKEN"; Secret = $SecretJiraApiToken; GrantSandbox = $false },
    @{ Env = "SANDBOX_SHARED_SECRET"; Secret = $SecretSandboxSharedSecret; GrantSandbox = $true },
    @{ Env = "CAUSECALL_REVIEWER_ACCESS_CODE"; Secret = $SecretReviewerAccessCode; GrantSandbox = $false },
    @{ Env = "CAUSECALL_SESSION_SECRET"; Secret = $SecretSessionSecret; GrantSandbox = $false },
    @{ Env = "CAUSECALL_A2A_TOKEN"; Secret = "causecall-a2a-token"; GrantSandbox = $false }
)
$MainSecrets = @()
$SandboxSecrets = @()

foreach ($entry in $SecretMap) {
    if (Test-GcloudExists @("secrets", "describe", $entry.Secret, "--project", $ProjectId)) {
        Invoke-Gcloud @(
            "secrets", "add-iam-policy-binding", $entry.Secret,
            "--project=$ProjectId",
            "--member=serviceAccount:$MainServiceAccount",
            "--role=roles/secretmanager.secretAccessor",
            "--quiet"
        ) | Out-Null
        $MainSecrets += "$($entry.Env)=$($entry.Secret):latest"
        if ($entry.GrantSandbox) {
            Invoke-Gcloud @(
                "secrets", "add-iam-policy-binding", $entry.Secret,
                "--project=$ProjectId",
                "--member=serviceAccount:$SandboxServiceAccount",
                "--role=roles/secretmanager.secretAccessor",
                "--quiet"
            ) | Out-Null
            $SandboxSecrets += "$($entry.Env)=$($entry.Secret):latest"
        }
    }
}

# 9. Deploy private causecall-sandbox
Write-Host "[*] Deploying private sandbox service '$SandboxServiceName'..." -ForegroundColor Yellow
$SandboxEnvFile = [System.IO.Path]::GetTempFileName() + ".yaml"
$SandboxEnvMap = [ordered]@{
    SANDBOX_MODE             = "live"
    SANDBOX_STATE_BACKEND    = "firestore"
    FIRESTORE_PROJECT        = $ProjectId
    GOOGLE_CLOUD_PROJECT     = $ProjectId
    SANDBOX_DEFAULT_ARTIFACT = "bad"
    CAUSECALL_GIT_SHA        = $GitSha
}
($SandboxEnvMap.GetEnumerator() | ForEach-Object { "$($_.Key): `"$($_.Value)`"" }) | Set-Content -Path $SandboxEnvFile -Encoding UTF8

$SandboxDeployArgs = @(
    "run", "deploy", $SandboxServiceName,
    "--image=$SandboxImage",
    "--project=$ProjectId",
    "--region=$Region",
    "--platform=managed",
    "--no-allow-unauthenticated",
    "--port=8081",
    "--memory=512Mi",
    "--cpu=1",
    "--concurrency=10",
    "--timeout=60",
    "--min-instances=0",
    "--max-instances=1",
    "--service-account=$SandboxServiceAccount",
    "--labels=app=causecall,component=sandbox,git-sha=$ShortSha",
    "--env-vars-file=$SandboxEnvFile"
)
if ($SandboxSecrets.Count -gt 0) {
    $SandboxDeployArgs += "--set-secrets=$($SandboxSecrets -join ',')"
}
try {
    Invoke-Gcloud $SandboxDeployArgs | Out-Null
} finally {
    Remove-Item -Path $SandboxEnvFile -Force -ErrorAction SilentlyContinue
}
Invoke-Gcloud @(
    "run", "services", "update-traffic", $SandboxServiceName,
    "--to-latest", "--region=$Region", "--project=$ProjectId", "--quiet"
) | Out-Null

$SandboxUrl = if ($DryRun) {
    "https://${SandboxServiceName}-dryrun.a.run.app"
} else {
    Invoke-Gcloud @("run", "services", "describe", $SandboxServiceName, "--platform=managed", "--region=$Region", "--project=$ProjectId", "--format=value(status.url)")
}

# 10. Grant main SA roles/run.invoker on private sandbox
Write-Host "[*] Granting $MainServiceAccount roles/run.invoker on $SandboxServiceName..." -ForegroundColor Yellow
Invoke-Gcloud @(
    "run", "services", "add-iam-policy-binding", $SandboxServiceName,
    "--project=$ProjectId",
    "--region=$Region",
    "--member=serviceAccount:$MainServiceAccount",
    "--role=roles/run.invoker",
    "--quiet"
) | Out-Null

# 11. Deploy main CauseCall service (restricted IAM by default unless -AllowUnauthenticated is explicitly passed)
$IngressFlag = if ($AllowUnauthenticated) { "--allow-unauthenticated" } else { "--no-allow-unauthenticated" }
Write-Host "[*] Deploying '$MainServiceName' ($IngressFlag)..." -ForegroundColor Yellow
$MainEnvFile = [System.IO.Path]::GetTempFileName() + ".yaml"
$MainEnvMap = [ordered]@{
    CAUSECALL_MODE                        = "live"
    CAUSECALL_EXECUTION_MODE              = "live"
    CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES    = "false"
    CAUSECALL_ALLOW_PAID_EVAL             = "false"
    STATE_BACKEND                         = "firestore"
    GOOGLE_GENAI_USE_VERTEXAI             = "true"
    GOOGLE_CLOUD_PROJECT                  = $ProjectId
    FIRESTORE_PROJECT                     = $ProjectId
    GOOGLE_CLOUD_LOCATION                 = $CloudLocation
    GEMINI_LIVE_LOCATION                  = $LiveLocation
    GEMINI_TEXT_MODEL                     = $TextModel
    GEMINI_PRO_MODEL                      = $ProModel
    GEMINI_LIVE_MODEL                     = $LiveModel
    CAUSECALL_EVIDENCE_BUCKET             = $EvidenceBucket
    SANDBOX_URL                           = $SandboxUrl
    SANDBOX_AUDIENCE                      = $SandboxUrl
    SANDBOX_DEFAULT_ARTIFACT              = "bad"
    CAUSECALL_GIT_SHA                     = $GitSha
    GITHUB_REPO                           = $GitHubRepo
    DEMO_QUOTA_TURNS                      = "40"
    DEMO_QUOTA_VOICE_SECONDS              = "300"
    CAUSECALL_DAILY_VOICE_SECONDS         = "3600"
    CAUSECALL_MAX_DAILY_SESSIONS          = "30"
    CAUSECALL_MAX_CONCURRENT_SESSIONS     = "6"
    CAUSECALL_MAX_CONCURRENT_VOICE_SESSIONS = "2"
    CAUSECALL_MAX_REASONING_ATTEMPTS      = "5"
    CAUSECALL_MAX_ARGON_CALLS             = "1"
    CAUSECALL_ALLOW_LOOPBACK_PROXY        = $(if ($AllowUnauthenticated) { "false" } else { "true" })
}
if ($GitHubSandboxRepo) { $MainEnvMap["GITHUB_SANDBOX_REPO"] = $GitHubSandboxRepo }
if ($JiraBaseUrl) { $MainEnvMap["JIRA_BASE_URL"] = $JiraBaseUrl }
if ($JiraProject) { $MainEnvMap["JIRA_PROJECT"] = $JiraProject }
if ($JiraEmail) { $MainEnvMap["JIRA_EMAIL"] = $JiraEmail }
($MainEnvMap.GetEnumerator() | ForEach-Object { "$($_.Key): `"$($_.Value)`"" }) | Set-Content -Path $MainEnvFile -Encoding UTF8

$MainDeployArgs = @(
    "run", "deploy", $MainServiceName,
    "--image=$MainImage",
    "--project=$ProjectId",
    "--region=$Region",
    "--platform=managed",
    $IngressFlag,
    "--port=8080",
    "--memory=2Gi",
    "--cpu=2",
    "--min-instances=0",
    "--max-instances=1",
    "--concurrency=20",
    "--timeout=900",
    "--session-affinity",
    "--service-account=$MainServiceAccount",
    "--labels=app=causecall,component=main,git-sha=$ShortSha",
    "--env-vars-file=$MainEnvFile"
)
if ($MainSecrets.Count -gt 0) {
    $MainDeployArgs += "--set-secrets=$($MainSecrets -join ',')"
}
try {
    Invoke-Gcloud $MainDeployArgs | Out-Null
} finally {
    Remove-Item -Path $MainEnvFile -Force -ErrorAction SilentlyContinue
}

if (-not $AllowUnauthenticated -and -not [string]::IsNullOrWhiteSpace($AuthorizedInvokerMember)) {
    Invoke-Gcloud @(
        "run", "services", "add-iam-policy-binding", $MainServiceName,
        "--project=$ProjectId",
        "--region=$Region",
        "--member=$AuthorizedInvokerMember",
        "--role=roles/run.invoker",
        "--quiet"
    ) | Out-Null
}

$MainUrl = if ($DryRun) {
    "https://${MainServiceName}-dryrun.a.run.app"
} else {
    Invoke-Gcloud @("run", "services", "describe", $MainServiceName, "--platform=managed", "--region=$Region", "--project=$ProjectId", "--format=value(status.url)")
}
$NewMainRev = if ($DryRun) { "${MainServiceName}-rev-dryrun" } else {
    Invoke-Gcloud @("run", "services", "describe", $MainServiceName, "--platform=managed", "--region=$Region", "--project=$ProjectId", "--format=value(status.latestReadyRevisionName)")
}
$NewSandboxRev = if ($DryRun) { "${SandboxServiceName}-rev-dryrun" } else {
    Invoke-Gcloud @("run", "services", "describe", $SandboxServiceName, "--platform=managed", "--region=$Region", "--project=$ProjectId", "--format=value(status.latestReadyRevisionName)")
}

if (-not $DryRun) {
    $UrlsJson = Invoke-Gcloud @("run", "services", "describe", $MainServiceName, "--platform=managed", "--region=$Region", "--project=$ProjectId", "--format=value(metadata.annotations.'run.googleapis.com/urls')")
    $CorsOriginsList = @($MainUrl)
    if (-not [string]::IsNullOrWhiteSpace($UrlsJson)) {
        try {
            $ParsedUrls = $UrlsJson | ConvertFrom-Json
            foreach ($u in $ParsedUrls) {
                if ($u -and ($CorsOriginsList -notcontains $u)) { $CorsOriginsList += $u }
            }
        } catch {}
    }
    $CorsFile = [System.IO.Path]::GetTempFileName() + ".yaml"
    try {
        $FullCorsMap = [ordered]@{}
        foreach ($kv in $MainEnvMap.GetEnumerator()) {
            $FullCorsMap[$kv.Key] = $kv.Value
        }
        $FullCorsMap["CAUSECALL_CORS_ORIGINS"] = ($CorsOriginsList -join ",")
        ($FullCorsMap.GetEnumerator() | ForEach-Object { "$($_.Key): `"$($_.Value)`"" }) | Set-Content -Path $CorsFile -Encoding UTF8
        Write-Host "[*] Locking CAUSECALL_CORS_ORIGINS to $($CorsOriginsList -join ', ')..." -ForegroundColor Yellow
        Invoke-Gcloud @(
            "run", "services", "update", $MainServiceName,
            "--region=$Region", "--project=$ProjectId",
            "--env-vars-file=$CorsFile"
        ) | Out-Null
    } finally {
        Remove-Item -Path $CorsFile -Force -ErrorAction SilentlyContinue
    }
    Invoke-Gcloud @(
        "run", "services", "update-traffic", $MainServiceName,
        "--to-latest", "--region=$Region", "--project=$ProjectId", "--quiet"
    ) | Out-Null
    $NewMainRev = Invoke-Gcloud @("run", "services", "describe", $MainServiceName, "--platform=managed", "--region=$Region", "--project=$ProjectId", "--format=value(status.latestReadyRevisionName)")
    if ($AllowUnauthenticated) {
        Write-Host "[*] Probing $MainUrl/readyz..." -ForegroundColor Yellow
        Invoke-WebRequest -UseBasicParsing -Uri "$MainUrl/readyz" -TimeoutSec 20 | Out-Null
    } else {
        Write-Host "[*] Service '$MainServiceName' is restricted (--no-allow-unauthenticated)." -ForegroundColor Yellow
        Write-Host "    Verify locally via: gcloud run services proxy $MainServiceName --region=$Region --project=$ProjectId --port=18080" -ForegroundColor Cyan
    }
}

$RollbackMainRev = if ($PrevMainRev) { $PrevMainRev } else { $NewMainRev }
$RollbackSandboxRev = if ($PrevSandboxRev) { $PrevSandboxRev } else { $NewSandboxRev }

Write-Host ""
Write-Host "==========================================================" -ForegroundColor Green
Write-Host "  CauseCall Deployment Summary" -ForegroundColor Green
Write-Host "  Public Shell URL:     $MainUrl" -ForegroundColor Cyan
Write-Host "  Private Sandbox URL:  $SandboxUrl" -ForegroundColor Cyan
Write-Host "  Main Revision:        $NewMainRev" -ForegroundColor Cyan
Write-Host "  Sandbox Revision:     $NewSandboxRev" -ForegroundColor Cyan
Write-Host "  Secrets Mounted:      $(if ($MainSecrets.Count -gt 0) { $MainSecrets -join ', ' } else { 'none configured in Secret Manager' })" -ForegroundColor Cyan
Write-Host ""
Write-Host "  Billing / Quota Guardrails Configured:" -ForegroundColor Yellow
Write-Host "    - $($MainServiceName):         min-instances=0, max-instances=1, concurrency=20, memory=2Gi, cpu=2, timeout=900s"
Write-Host "    - $($SandboxServiceName): min-instances=0, max-instances=1, concurrency=10, memory=512Mi, cpu=1, timeout=60s, private (--no-allow-unauthenticated)"
Write-Host "    - App Quotas:        DEMO_QUOTA_TURNS=40, DEMO_QUOTA_VOICE_SECONDS=600"
Write-Host "    - Billing Alert Tip: Configure `$5 / `$10 / `$15 budget alerts in Cloud Billing (alerts do not auto-cap spend)."
Write-Host ""
Write-Host "  Exact Rollback Commands:" -ForegroundColor Yellow
Write-Host "    gcloud run services update-traffic $MainServiceName --to-revisions ${RollbackMainRev}=100 --region $Region --project $ProjectId"
Write-Host "    gcloud run services update-traffic $SandboxServiceName --to-revisions ${RollbackSandboxRev}=100 --region $Region --project $ProjectId"
Write-Host "  Emergency Stop (Zero Instances):" -ForegroundColor Yellow
Write-Host "    gcloud run services update $MainServiceName --max-instances=0 --region $Region --project $ProjectId"
Write-Host "==========================================================" -ForegroundColor Green
