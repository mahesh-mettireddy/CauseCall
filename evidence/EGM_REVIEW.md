# CauseCall Elephant–Goldfish (EGM) Review Ledger

- **Method**: Independent fresh-context `egm-*` Goldfish reviewer agents (`egm-design` + `egm-codebase-details`), with restricted read-only file/test context and zero builder self-praise or shared reviewer conclusions during independent passes, plus Elephant remediation and fresh-context verification.
- **Note**: Official remote EGM plugin SaaS execution was not invoked externally; independent fresh-context subagents executed locally via the installed Antigravity `egm` plugin (`0.1.1`) subagent definitions.

---

## Round 1 — Independent Fresh-Context Audits (Pre-Remediation)

### Reviewer A: `egm-design` (Conversation `8022e7bf-0665-4f71-8612-fc5f62be1dee`)
- **Role**: Hostile Design & Security Critic
- **Verdict Prior to Fixes**: **REJECT** (`4 Critical`, `7 High`, `5 Medium`, `1 Low` = 17 findings)

| # | Severity | Finding | Elephant Adjudication & Fix Applied | Status |
|---|---|---|---|---|
| D1 | CRITICAL | Unauthenticated external `GITHUB_TOKEN` writes & mutation/cost routes (`/api/investigations*`, `/api/live/{sync,trigger}`, `/api/audit/*`, `/api/eval/run`, `/api/chat/stream`, `/api/voice/*`, `/api/connectors/*`, `/api/ingest/upload`, `/a2a`) | Gated `/api/investigations*`, `/api/live/*`, `/api/eval/run`, and `/api/audit/*` outside `local` mode (`403` / authenticated reviewer), added session checks to `/api/chat/stream`, `/api/voice/*`, `/api/connectors/*`, `/api/ingest/upload`, and required `CAUSECALL_A2A_TOKEN` or session on `/a2a` outside local mode (`api/main.py`, `api/a2a.py`, `api/chat.py`, `api/voice.py`, `api/connectors.py`, `api/ingest.py`). | FIXED & TESTED (`test_egm_fixes.py`) |
| D2 | CRITICAL | Voice `propose_action` bypasses `ActionService.propose()` and `_voice_approval_executor` crashes (`AttributeError` on `prop.expected_*`) | Delegated `_default_propose_action()` to `ActionService.propose()`, fixed `proposal.get("incident_revision")` / `action_revision` in `_voice_approval_executor` (`api/main.py`, `causecall/voice_gateway.py`). | FIXED & TESTED (`test_voice_live_confirm_speech_with_wired_main_app`) |
| D3 | CRITICAL | Multi-effect non-atomic `execute_operation`, lost partial receipts, missing Jira readback marker, and side-effectful `reconcile_operation` | Added single-transaction CAS helpers (`create_proposal_cas`, `claim_operation_effect_cas`, `record_operation_effect_cas`) in `SQLiteStateStore` & `FirestoreStateStore`, strict Jira GET readback checking `CauseCall-Marker`, sandbox `staged_operation_id` verification, and made `reconcile_operation` purely read-only (`POST /api/operations/{id}/reconcile`). | FIXED & TESTED (`test_egm_fixes.py`) |
| D4 | CRITICAL | AST sandbox escape in `engine/adapters/live_adapter.py` (`app` / `app.config` imports & handler attributes) | Removed `"app"` / `"app.config"` and dangerous handler attributes from `_validate_safe_live_python()`. | FIXED & TESTED (`test_egm_fixes.py`) |
| D5 | HIGH | Rate limiting unwired (`SlowAPIMiddleware` missing) & ephemeral session secret breaks multi-instance auth | Added `SlowAPIMiddleware`, rate-limited `/api/demo/session`, failed closed in `get_session_secret()` outside `local` mode (`api/main.py`, `api/causecall_routes.py`, `causecall/auth.py`). | FIXED & TESTED (`test_egm_fixes.py`) |
| D6 | HIGH | Proposal `create` multi-txn race, unvalidated proposal `edit` targets, and silent `cutoff.py` PR fallback | Enforced `get_allowed_github_repos()` / `get_allowed_jira_projects()` allowlists & `PIIGuard` scrubbing on `edit` and `approve`, loaded all 5 `_REVIEWED_FIXED_FILES` (`cutoff.py`, `daily_limit.py`, `calculator.py`, `idempotency.py`, `sms.py`) without silent fallback, checked explicit allowlisted remediation path. | FIXED & TESTED |
| D7 | HIGH | Cloud Run env defaults unset (`SANDBOX_MODE`, `TRIAGEPILOT_PERSISTENCE`, `CAUSECALL_A2A_TOKEN`), MCP quota/role bypass, global `LiveLogAdapter` | Updated `scripts/deploy_gcp.{ps1,sh}`, enforced reviewer + `incidents:write` + 1-turn quota on MCP `investigate_incident`, replaced global adapter fallback with ContextVars `_MCP_STORE_VAR`/`_MCP_SANDBOX_VAR`. | FIXED & TESTED (`test_mcp_investigate_rejects_guest_and_consumes_quota`) |
| D8 | HIGH | Voice WS sub-second quota bypass, parallel sockets, URL query `?token=`, re-init leakage, global audit leak | Removed `?token=` query auth, capped 1 active WS per `session_id`, debited min 1s quota & re-checked expiry, cleared stale `pending_proposal` on `session_init`, removed `session_id`/`tenant_id` from global `engine.audit`, added barge-in invalidation + debounced UI `barge_in`. | FIXED & TESTED (`test_egm_fixes.py`) |
| D9 | HIGH | Fee-anomaly regression gate broken (`0.125` vs `Decimal ROUND_HALF_UP`) & unchecked `clock_override_utc` | Computed exact `Decimal ROUND_HALF_UP` expected fee in `SandboxClient` / `ActionService` & `transfers-demo-app`; enforced `clock_override_utc` check in `verify_and_close_incident`. | FIXED & TESTED |
| D10 | HIGH | Global cross-tenant sandbox state & log/record exposure | Added `tenant_id` partitioning to `sandbox_state`, `idempotency_keys`, and `/api/logs` in `transfers-demo-app`; verified tenant matching on sandbox GET/logs. | FIXED & TESTED |
| D11 | HIGH | SSRF DNS rebinding, path/query injection, and unbounded HTTP read in `engine/live_connectors.py` | Hardened `_validate_url`, disallowed query/fragment smuggling in repo slug, bounded streaming read to `524_288` bytes, and capped cache entries. | FIXED & TESTED |
| D12 | MEDIUM | Non-transactional `engine/audit.py` chain race ($O(N^2)$ read) | **DEFERRED / MITIGATED**: Legacy global audit endpoints are gated outside `local` mode (`401`/`403`); authoritative scoped CauseCall audit events use transactional SQLite/Firestore (`incident_events` / `operation_ledger`). Preserved file store only for baseline regression compatibility. | MITIGATED |
| D13 | MEDIUM | PII redaction coverage (`AIza`, `github_pat_`, `Authorization`, `scrub_payload` tokens, phone false positives on IDs) | Added API key / token regexes to `PIIGuard`, token-key redaction in `scrub_payload` while preserving `_ID_KEY_FIELDS` (`incident_id`, `proposal_id`, `operation_id`, `transfer_id`, `trace_id`). | FIXED & TESTED |
| D14 | MEDIUM | `RequestSizeLimitMiddleware` 64 KB cap blocks 2 MB uploads, bypasses CORS, inherits `HTTPException` | Placed `CORSMiddleware` outermost, raised `_PayloadTooLargeError(HTTPException)` with 2 MB cap on `/api/ingest/upload` and 64 KB elsewhere. | FIXED & TESTED |
| D15 | MEDIUM | Transaction deduplication invalidates pending proposals when `AWAITING_APPROVAL` | Superseded active pending proposals atomically when transaction deduplication bumps revision in `AWAITING_APPROVAL` (`api/causecall_routes.py`). | FIXED & TESTED |
| D16 | MEDIUM | Root container writable `/app`, `requirements.lock` `pywin32`, fail-open sandbox secret, CORS mismatch | Restricted container writes to `/app/data`, kept cross-platform `requirements.txt`, failed closed `/api/artifacts/stage` outside local if `SANDBOX_SHARED_SECRET` missing, added same-origin validation + `--proxy-headers` + localhost-bound compose port. | FIXED & TESTED |
| D17 | LOW | Stale `MCPServer` `ToolRegistry` per-request mutation & unbounded caches | Removed per-request `_registry` mutation in favor of async `ContextVar` scoping (`causecall/tool_registry.py`, `api/causecall_routes.py`). | FIXED & TESTED |

### Reviewer B: `egm-codebase-details` (Conversation `b4385e3c-1cb4-4e4d-9bbe-95f57e78166d`)
- **Role**: Pedantic Codebase Details & Fidelity Auditor
- **Verdict Prior to Fixes**: **CONDITIONAL / REJECT UNTIL FIXED** (`1 Critical`, `4 High`, `4 Medium`, `1 Low` = 10 findings)

| # | Severity | Finding | Elephant Adjudication & Fix Applied | Status |
|---|---|---|---|---|
| C1 | CRITICAL | `_voice_approval_executor` `AttributeError` (`prop.expected_incident_revision`) | Fixed dictionary field lookup (`incident_revision`, `action_revision`) and added end-to-end WS wired test. | FIXED & TESTED |
| C2 | HIGH | Unauthenticated legacy routes & in-process `importlib.reload` | Gated legacy/eval/live routes outside local mode; preserved baseline eval tests under local dev gating. | FIXED & TESTED |
| C3 | HIGH | Voice `propose_action` divergence, challenge hash / confirm verb regex / barge-in gaps | Delegated to `ActionService.propose()`, aligned `_CONFIRM_VERB_RE` (`confirm\|confirmed\|approve\|approved`), wired barge-in invalidation. | FIXED & TESTED |
| C4 | HIGH | `/readyz` attribute/env drift (`TRIAGEPILOT_EXECUTION_MODE`, `backend_mode`) & `AIRuntime` ignoring `GEMINI_API_KEY` / model env vars | Fixed `/readyz` (`execution_mode`, `state_backend`, `state_backend_ready`, `defaults`) and updated `engine/ai_runtime.py` to honor `GEMINI_API_KEY`, `GEMINI_TEXT_MODEL`, `GEMINI_PRO_MODEL`. | FIXED & TESTED |
| C5 | HIGH | Frontend-backend drift (`WorkspaceScreen.tsx` repo/project & AbortSignal, `AuditDrawer.tsx` wrong endpoint/field, `api.ts` missing `follow=true` & sandbox APIs) | Updated `ui/src/{App.tsx,api.ts,types.ts}`, `WorkspaceScreen.tsx`, `AuditDrawer.tsx`, `VoiceLiveBar.tsx`; fixed tablet `768px` header overlap in `App.tsx` and rebuilt UI. | FIXED & TESTED (`ui` build + Playwright QA PASS) |
| C6 | MEDIUM | `_REVIEWED_FIXED_FILES` missing `calculator.py`, `idempotency.py`, `sms.py` | Loaded all 5 fixed artifacts cleanly from disk; added `"app/transfers/idempotency.py"` to `_ALLOWLISTED_REMEDIATION_PATHS`. | FIXED & TESTED |
| C7 | MEDIUM | Proposal `edit` missing allowlists & `PIIGuard` scrubbing | Applied `get_allowed_github_repos()`, `get_allowed_jira_projects()`, and `PIIGuard` scrubbing on both edit and approve (`causecall/integrations/providers.py`). | FIXED & TESTED |
| C8 | MEDIUM | `api/chat.py` auth/quotas & `api/a2a.py` `message/stream` JSON response / process-local `_A2A_TASK_MAP` | Enforced session auth on `api/chat.py`, rejected unsupported JSON-RPC `message/stream` cleanly (`-32601`), scoped `_A2A_TASK_MAP` entries by caller scope (`api/a2a.py`), and pinned `--max-instances=1` in Cloud Run deploy scripts until distributed task storage replaces in-process state. | FIXED & DOCUMENTED |
| C9 | MEDIUM | Docs path drift (`README.md`, `TASKS.md`, `REQUIREMENTS_TRACEABILITY.md`, `SUBMISSION.md`, `ARCHITECTURE.md`, `DEPLOYMENT.md`, missing `evidence/*`) | Fixed `docs/` paths, created `README.md`, `docs/DEMO_AND_JUDGE_GUIDE.md`, `evidence/test-results.json`, `evidence/EGM_REVIEW.md`, `evidence/RELEASE_VERDICT.md`. | FIXED & TESTED |
| C10 | LOW | Residual upstream package branding (`ui/package.json`) & minor hygiene | Renamed UI package to `"causecall-ui"`; retained upstream TriagePilot lineage explicitly per MIT `NOTICE` / `docs/SOURCES.md` provenance requirement. | FIXED |

---

## Round 2 — Independent Fresh-Context Verification Pass (`14b482ea-e06c-49f8-a8cb-1be1b235fb6b`)

- **Role**: Independent Final Goldfish Verification Auditor
- **Pre-Fix Verdict**: **CONDITIONAL** (`2 High`, `6 Medium`, `1 Low` = 9 findings locally; Cloud / Live Providers `BLOCKED`)

| # | Severity | Finding | Elephant Adjudication & Fix Applied | Status |
|---|---|---|---|---|
| V1 | HIGH | `GET /api/sandbox/artifacts` called `authenticate_request(...)` without binding `session`, raising `NameError` -> HTTP `503` (`api/causecall_routes.py:312`) | Bound `session = authenticate_request(...)`, added `/api/sandbox/artifacts` check to `scripts/smoke_e2e.py` (`14/14`), and added pytest regression test (`test_round2_goldfish_fixes_artifacts_workflow_and_confirmation_phrase`). | FIXED & TESTED |
| V2 | HIGH | Missing `evidence/RELEASE_VERDICT.md` + factual symbol/test-count/`--max-instances` drift in `evidence/EGM_REVIEW.md` and `README.md` | Authored `evidence/RELEASE_VERDICT.md`, corrected `get_allowed_github_repos()`, `get_allowed_jira_projects()`, `_A2A_TASK_MAP`, `--max-instances=1`, and updated `README.md` with exact `316` root + `6` sandbox counts. | FIXED & VERIFIED |
| V3 | MEDIUM | `causecall/workflow.py:154` fallback imported nonexistent `causecall.sandbox_client` | Updated import to `causecall.integrations.sandbox_client` and tested `_resolve_sandbox_client()` in `test_egm_fixes.py`. | FIXED & TESTED |
| V4 | MEDIUM | `AuthenticatedMCPASGIApp` authenticated against stale `self._store_getter()` before checking `app.state` (`causecall/tool_registry.py:553-577`) | Resolved `resolved_store` from `app.state` first and shared it across authentication and ContextVar tool execution. | FIXED & VERIFIED |
| V5 | MEDIUM | `COMPLETED` sandbox logs in `transfers-demo-app/app/sandbox_store.py:701` omitted `tenant_id` | Added `tenant_id=_state_scope(req.tenant_id)` to `done_log` and verified via `transfers-demo-app/tests/test_sandbox_service.py`. | FIXED & TESTED |
| V6 | MEDIUM | `run_sandbox_transaction` called `store.update_incident_cas` outside `_raise_mapped` (`api/causecall_routes.py:254`) | Wrapped `store.update_incident_cas` in `try ... except StoreError as exc: _raise_mapped(exc)` (HTTP 409 on conflict). | FIXED & VERIFIED |
| V7 | MEDIUM | `VoiceLiveBar.tsx` ignored `confirmation_executed` & `proposal_readback_invalidated`; `WorkspaceScreen.tsx` SSE omitted `effect_failed` / `operation_reserved` | Added UI handlers for `confirmation_executed` and `proposal_readback_invalidated` in `VoiceLiveBar.tsx` and added `effect_failed` / `operation_reserved` to SSE refresh list in `WorkspaceScreen.tsx`; rebuilt UI (`npm run build`). | FIXED & TESTED |
| V8 | MEDIUM | Cloud Run `--max-instances=2` risked split-brain on in-process `_A2A_TASK_MAP`, `_EVENT_BUS`, `_ACTIVE_VOICE_SOCKETS`, and `InvestigationManager` | Pinned `--max-instances=1` on both `scripts/deploy_gcp.ps1` and `scripts/deploy_gcp.sh`. | FIXED |
| V9 | LOW | `"no "` substring false positive (`"scenario 1"`) in `causecall/store.py:139` & docstring drift in `causecall/voice_gateway.py:416` | Switched to `re.search(r"\bno\b", stripped)` (verified with `"confirm scenario 1 action"` test) and aligned docstring at `voice_gateway.py:416`. | FIXED & TESTED |

---

## Final Post-Round-2 Verification Summary (Zero Open Critical / High Issues Locally)

1. **`pytest -q` (root)**: **`316 passed, 0 failed, 0 skipped, 32 warnings` in `115.43s`**.
2. **`transfers-demo-app` `pytest -q`**: **`6 passed, 0 failed` in `1.63s`**.
3. **UI Production Build**: `tsc -b && vite build` exit `0` (`1590 modules`, `316.40 kB` JS, `8.90s`).
4. **Live Smoke E2E (`scripts/smoke_e2e.py`)**: **`14/14 PASS`** against live SQLite + isolated HTTP `transfers-demo-app` (including `GET /api/sandbox/artifacts`).
5. **Playwright Visual/Functional QA (`scripts/run_browser_qa.py`)**: **`PASS`** across `1440x900` (`518ms`), `768x1024` (`406ms`), `360x800` (`672ms`), zero console/page errors, zero overflow.
6. **Secret & License Scan (`scripts/secret_license_scan.py`)**: Clean (`0` findings); final post-doc scan executed prior to push.

---

## Round 3 — Release Candidate Fresh-Context Goldfish Audit (`26ba3d86-e0ad-4dbe-bb73-384fde79583a`)

- **Scope**: Branch `feat/causecall-release` covering LangGraph harness migration, Gemini 4 ThinkingLevel compatibility, voice non-mutation enforcement, patch/digest binding, 3-way ablations + bounded live Vertex check, Dockerfile/CI/deploy scripts, and `README.md` accuracy.
- **Pre-Fix Verdict**: **REJECT** (`1 Critical`, `4 High`, `4 Medium`, `2 Low` = 11 findings)

| # | Severity | Finding | Elephant Adjudication & Fix Applied | Status |
|---|---|---|---|---|
| R1 | CRITICAL | Unimported `Path` caused `NameError` crash in Goldfish bounded correction (`causecall/workflow.py:1398-1399`) | Imported `from pathlib import Path` and added `test_goldfish_audit_findings_regressions` exercising `_node_goldfish_verify` bounded correction. | FIXED & TESTED |
| R2 | HIGH | `HttpSandboxClient.stage_artifact` omitted `staged_modules` and `artifact_digest`, silently triggering `ActionService` `TypeError` fallback | Added optional `staged_modules` and `artifact_digest` arguments & JSON body fields in `causecall/integrations/sandbox_client.py` + regression assertion. | FIXED & TESTED |
| R3 | HIGH | 3-way ablation did not isolate Arm A from Argon escalation, reported `held_out_test_hit_rate=1.0` with empty held-out list, and marked `S11` `cause_reproduced=True` | Added `tool_budget_override` + `disable_pro_escalation` to `InvestigationCreateRequest`, isolated Arm A strictly onto Hydrogen Routine Pass (`eval/ablations.py`), computed `held_out_test_hit_rate=None` when empty, set `cause_reproduced=None` when no culprit/healthy-op applies (`eval/metrics.py`), and re-ran live Vertex ablation (`evidence/live-vertex-eval.json`). | FIXED & TESTED |
| R4 | HIGH | Cloud Run GCS env-var mismatch (`CAUSECALL_EVIDENCE_BUCKET` vs `CAUSECALL_GCS_BUCKET`) and summary `max-instances=2` echo | Updated `api/causecall_routes.py` to check `CAUSECALL_EVIDENCE_BUCKET` (with `CAUSECALL_GCS_BUCKET` fallback) and fixed `--max-instances=1` echo in `scripts/deploy_gcp.{ps1,sh}`. | FIXED & VERIFIED |
| R5 | HIGH | `create_demo_session` allowed `reviewer` mutation scopes without `CAUSECALL_REVIEWER_ACCESS_CODE` even in `CAUSECALL_MODE=live` | Restricted open visitor/reviewer fallback solely to `CAUSECALL_MODE=local`; `live` mode fails closed to `guest_readonly` when `CAUSECALL_REVIEWER_ACCESS_CODE` is missing or invalid (`causecall/auth.py`). | FIXED & TESTED |
| R6 | MEDIUM | `compute_3d_routing` model selection & specialist budget not forwarded into `InvestigationCreateRequest` | Forwarded `tool_budget_override` and `disable_pro_escalation` from `RoutingDecision` into `InvestigationManager` in `causecall/workflow.py` (`timeout=120.0`). | FIXED & TESTED |
| R7 | MEDIUM | `FirestoreStateStore` lacked `verify_tenant_audit_chain` | Extracted shared `_verify_audit_entries` helper and implemented `verify_tenant_audit_chain` on both `SQLiteStateStore` and `FirestoreStateStore` (`causecall/store.py`). | FIXED & TESTED |
| R8 | MEDIUM | Unused `_voice_approval_executor` remained attached on `app.state` in `api/main.py` | Removed `_voice_approval_executor` and `target_app.state.voice_approval_executor` from `api/main.py` cleanly. | FIXED & VERIFIED |
| R9 | MEDIUM | Legacy `TriagePilot` and `Gemini 2.5 Flash` strings leaked in `report_agent.py`, `ProofModal.tsx`, `api/main.py`, `api/voice.py` | Updated labels/titles/loggers to `CauseCall` / `Gemini Vision OCR` / `Gemini multimodal` and rebuilt UI. | FIXED & VERIFIED |
| R10 | LOW | Missing `Optional` import in `engine/ai_runtime.py` broke `typing.get_type_hints(build_thinking_config)` | Imported `Optional` in `engine/ai_runtime.py` and verified `get_type_hints(build_thinking_config)` in pytest. | FIXED & TESTED |
| R11 | LOW | `Dockerfile` lacked `--uid 10001` and `README.md` / `docs/ARCHITECTURE.md` claimed read-only rootfs and wrong `CAUSECALL_SQLITE_PATH` default | Pinned `-g 10001` / `-u 10001` in `Dockerfile`, updated docs to state writes scoped to `/app/data` and `data/causecall.db` default. | FIXED & VERIFIED |

---

## Final Post-Round-3 & Focused Hardening Verification Summary

1. **Focused Hardening Goldfish Audit (`f1eaa235-d97c-439c-bee7-e6a27dbc31e8`, post-`ff66c60`)**: Verified zero `CRITICAL`/`HIGH` defects across paid-call budget guard (`engine/ai_runtime.py`, `tests/conftest.py`), no cross-tier fallback multiplication, `ToolBudgetExceeded` short-circuit in all 5 specialists, ADK/Pi retirement, and offline benchmark honesty. Resolved the remaining `MEDIUM` (`CAUSECALL_*` primary env vars in `observability.py`, `persistence.py`, `ai_runtime.py`) and `LOW` (`budget > 0` retry re-reservation inside fallback loop, `GeminiLiveSessionBridge.start` unmocked budget check, docstring cleanup).
2. **`pytest -q --import-mode=importlib` (root)**: **`324 passed, 0 failed, 0 skipped, 0 warnings`** (`184.87s`, deterministic/mocked; `engine.adk_orchestration` & `engine.pi_harness` retired).
3. **`transfers-demo-app` `pytest -q`**: **`6 passed, 0 failed`** (`1.92s`).
4. **`evals/run_benchmarks.py`**: **`25/25 PASS`** (offline executed security/reliability assertions, zero paid model calls).
5. **Bounded Live Vertex AI Ablation (`evidence/live-vertex-eval.json`)**: Preserved without re-running (`provider=vertex_ai`, `gemini-4-hydrogen` / `gemini-4-argon`, `mode_a` hit `0.5` `$0.000517`, `mode_b` hit `1.0` `$0.00353`, `mode_c` hit `1.0` `$0.003943`, `S01 goldfish=agreed`, `S11 goldfish=disputed`).
6. **UI Production Build**: `tsc -b && vite build` exit `0` (`1590` modules, `344.25 kB` JS, `48.25 kB` CSS).
7. **Live Smoke E2E (`scripts/smoke_e2e.py`)**: **`14/14 PASS`** (`CAUSECALL_EVAL_MODE=1`, `CAUSECALL_MAX_EVAL_MODEL_CALLS=0`).
8. **Playwright QA (`scripts/run_browser_qa.py`)**: **`PASS`** across `1440x900` (`1412ms`), `768x1024` (`500ms`), `360x800` (`786ms`), zero console/page errors, zero overflow.
9. **Secret & License Scan (`scripts/secret_license_scan.py`)**: Clean (`0` findings).
