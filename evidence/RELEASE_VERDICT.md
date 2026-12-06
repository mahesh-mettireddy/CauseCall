# CauseCall Release Verdict

- **Branch / Candidate**: `feat/causecall-release` (`761115b5dda4d6e258099d628d3648e166a02367`) targeting `https://github.com/mahesh-mettireddy/CauseCall` (`main`, PR `#1`)
- **Date**: 2026-12-05
- **Live Public Production Deployment**: **LIVE & VERIFIED** (`https://causecall-staging-vwwtwgefpa-el.a.run.app`, Revision `causecall-staging-00024-jr2`)
- **Private Sandbox Deployment**: **PRIVATE & VERIFIED** (`https://causecall-sandbox-staging-vwwtwgefpa-el.a.run.app`, Revision `causecall-sandbox-staging-00008-hcb`, `--no-allow-unauthenticated` -> HTTP `403` to Internet)
- **GitHub Actions CI (Commit `761115b`)**: **PASS** (Run `47549962873`, all 3 jobs including Trivy container vulnerability scan)
- **Cloud Build Provenance**: Build ID `74fff5f7-e6f3-4282-90f9-d41308a03793` (`SUCCESS`)
  - `causecall`: `sha256:f338b59526b578680190432942c3533ba6790500019a6a3392a9d6d5919af6e9`
  - `causecall-sandbox`: `sha256:6623b645d9a6ba6c15a29402c3533ba6790500019a6a3392a9d6d5919af6e9`
- **Human Microphone Voice UAT**: **PENDING_MANUAL** (`docs/MANUAL_VOICE_EVALUATION.md` cases `MVC-04..08`, `MVC-11..13` — ready to execute on live public URL under `--preset testing`)
- **Overall Release Determination**: **PRODUCTION LIVE — READY FOR DEMO RECORDING & POST-DEMO SUSTAINABLE QUOTA LOCK**

---

## 1. Executed Evidence (Live Public Production & Consolidated Suite)

| Gate | Command / Scope | Result | Observed Metrics | Evidence Artifact |
|---|---|---|---|---|
| Root Test Suite (`761115b`) | `.venv\Scripts\python.exe -m pytest -q --import-mode=importlib` (`CAUSECALL_MAX_EVAL_MODEL_CALLS=0`) | **PASS** | `331 passed, 0 failed` (`0` paid model calls) | [test-results.json](test-results.json) |
| Isolated Sandbox Suite (`761115b`) | `transfers-demo-app` pytest | **PASS** | `8 passed, 0 failed` (includes Firestore `db_path=None` regression) | [test-results.json](test-results.json) |
| Security & Reliability Benchmarks | `evals/run_benchmarks.py` | **PASS** | `25/25 PASS` offline assertions (`PII Egress 8/8`, `SSRF 9/9`, `ROI 4/4`, `Failover 4/4`) | [test-results.json](test-results.json) |
| Bounded Live Vertex AI Ablation | Preserved `evidence/live-vertex-eval.json` | **PASS** | `gemini-4-hydrogen` / `gemini-4-argon`: `mode_a=0.5`, `mode_b=1.0`, `mode_c=1.0` (`held_out_test_hit_rate=null`) | [live-vertex-eval.json](live-vertex-eval.json) |
| Live Public Production Smoke (`761115b`) | `scripts/smoke_e2e.py --timeout 240 --base-url https://causecall-staging-vwwtwgefpa-el.a.run.app` | **PASS** | `14/14 PASS` (live Vertex AI turn `35834ms`, SSE live/replay, proposal governance, Firestore receipts, MCP 9 tools) | [smoke-e2e-report.json](smoke-e2e-report.json) |
| Live Public Playwright Browser QA (`761115b`) | `scripts/run_browser_qa.py --base-url https://causecall-staging-vwwtwgefpa-el.a.run.app` | **PASS** | `1440x900` (`969ms`), `768x1024` (`687ms`), `360x800` (`674ms`), `0` console/page errors, `0` overflow | [browser-qa-report.json](screenshots/browser-qa-report.json) |
| Live Acceptance, Security, GCS, `/verify` & Runtime Quotas | `verify_prod_public.py` against `https://causecall-staging-vwwtwgefpa-el.a.run.app` | **PASS** | Visitor isolation, PII attachment scrub, `403` external write block, before/after `/verify` regression (`verified=true, closed=true`), private GCS export, `404`/`403` route hardening, `--preset sustainable`, dynamic cap & kill switch (`429`/`503`) | [prod-acceptance-results.json](prod-acceptance-results.json) |
| Secret & License Scan | `scripts/secret_license_scan.py` | **PASS** | `325` tracked files scanned, `0` findings; MIT `LICENSE` and `NOTICE` intact | — |
| Fresh-Context Goldfish Audits | `26ba3d86` + `f1eaa235` | **PASS** | Zero open Critical/High issues | [EGM_REVIEW.md](EGM_REVIEW.md) |

---

## 2. Production Fixes Verified During Live Public Launch

1. **Firestore Sandbox State Pass-Through (`transfers-demo-app/app/sandbox_store.py`)**: Live `/verify` testing caught `execute_sandbox_transaction` and `run_sandbox_regression` coercing `db_path=None` into a local SQLite fallback path before consulting Firestore `sandbox_state`, preventing staged `fixed` state resolution on Cloud Run. Fixed and regression-tested (`test_execute_and_regression_preserve_firestore_backend_when_db_path_none`).
2. **Closure Gate Attribute Fix (`api/causecall_routes.py`)**: Live `/verify` testing caught `verify_incident_route` accessing nonexistent `verification.failed_count` instead of `verification.pytest_passed and verification.same_input_verified`. Fixed and covered by FastAPI route regression test (`test_verify_incident_route_returns_verified_closure_payload`).

---

## 3. Remaining Human / Operational Steps

1. **Manual Voice UAT (`docs/MANUAL_VOICE_EVALUATION.md`)**: Execute human microphone checks (`MVC-04..08`, `MVC-11..13`) on `https://causecall-staging-vwwtwgefpa-el.a.run.app` while `--preset testing` is active.
2. **Demo Recording & Post-Demo Quota Reduction**: After recording the 105-second product demo on the live URL, execute `.venv\Scripts\python.exe scripts\manage_quotas.py --project causecall --preset sustainable --updated-by operator` to lock sustainable limits (`30` daily visitors, `4` concurrent, `2` concurrent voice, `300s`/session, `3600s`/day voice, `20` turns, `5` reasoning attempts, `1` complex escalation) without rebuilding or redeploying.
