# CauseCall public release runbook

**Decision on 5 December 2026 (IST)** — Keep the application private and PR #1 open. Public invocation and merge are authorized after the usage, security, and manual acceptance gates pass.

## Verified candidate

- [PR #1](https://github.com/mahesh-mettireddy/CauseCall/pull/1) and [GitHub CI](https://github.com/mahesh-mettireddy/CauseCall/actions/runs/47539485052) point to `8f6192dbfaabbbaa6f21dc962d31090b51fc752e`. Python tests and secret/license scan, frontend build and audit, and container vulnerability scan passed.
- The main service routes 100% to `causecall-staging-00010-hzs`. The deployed digest is `sha256:72339c5a099900795eee0df51dae5eae5255a95fa7bb6b92112369e20d567ce8`. Cloud Build `d6547ab2-3f41-4492-a55f-e3ab013e8b5f` produced that digest. All 187 uploaded files matched a fresh archive of the pinned commit byte for byte. The pinned source tarball SHA-256 is `84c31dcebef268bea2e56464e0ea6241a8c463a853103c38409f8e9ae4e5ebb7`.
- The private sandbox uses `causecall-sandbox-staging-00002-vvk`, digest `sha256:949f5bf322003aded7bbe26da5b3a09fe7149152a2e9d480ef7ea059f9a604a5`, from `f65a79ffd5cae4b9aa3b9ea7178e1c0d89555a16`. The sandbox source directory matches that commit. Both services have a zero minimum instance count. The voice-test traffic tag is absent.
- Unauthenticated requests to the main service and private sandbox returned `403`. The sandbox grants service-level invocation to the CauseCall runtime service account. Evidence bucket public access prevention is enforced and uniform bucket-level access is enabled.

## Unmet release gates

| Requirement | Verified status |
| --- | --- |
| 30 visitor sessions per day | Active staging has a Firestore transaction-backed cap of 30 session creations per UTC day. The counter was 33 on 5 December following earlier private trials. The next natural rollover is 05:30 IST on 6 December. Keep existing quota records. |
| At most two concurrent voice sessions | The active socket map is process-local and keyed by individual session. A durable voice-specific admission limit is missing. |
| Five minutes of voice per session | Firestore persists elapsed voice debits, and an earlier private session exhausted its 120-second allowance. The requested 300-second public limit and provider-side shutdown at the cap still need verification. |
| 60 minutes of aggregate voice per day | The daily Firestore record counts session creations. It does not reserve or record aggregate voice seconds. |
| Five reasoning calls per session, including retries | The shared evaluation call counter is process-local. The durable store counts turns, tool calls, and selected Argon operations, without reserving every provider attempt against the caller's session. |
| One complex-model escalation per session | Selected workflow branches debit the Argon counter. Coverage across provider routes and retries is unverified. |
| Zero paid automated evaluations | The default staging model-call budget is zero. The final GitHub CI run and release checks issued zero paid Vertex AI evaluations. |
| Administrator emergency kill switch | An operator can deploy `VOICE_ENABLED=false` to disable admission on the new revision. Immediate termination of active provider sessions is unverified. |
| Public surface limited to intended routes | FastAPI `/docs`, `/redoc`, and `/openapi.json` each returned `200` behind Cloud Run IAM. Disable or separately restrict these before anonymous access. The eval-results route returned `503` with its evaluation module excluded from the runtime image. |

Cloud Monitoring reported nine `BidiGenerateContent` invocations, one `GenerateContent` invocation, and 198,392 aggregate consumed tokens in the queried project window (5 December, 20:50–21:45 IST). These are provider project metrics. The app cannot reconcile them to individual session reservations or billed cost. [Google Cloud model observability](https://docs.cloud.google.com/gemini-enterprise-agent-platform/models/model-observability)

The operator confirmed English, Hindi, Telugu, and an incident-attached follow-up in the same call. Complete and record the [remaining manual cases](MANUAL_VOICE_EVALUATION.md) with the operator, including Hinglish, Tenglish, background noise, interruption timing, and spoken proposal read-back. Formal pass labels require the prescribed observations and measurements.

## Release procedure after the gates pass

1. Verify the exact commit and CI checks on PR #1. Prove the usage limits against a durable store, including retries, parallel connections, instance replacement, session exhaustion, and UTC rollover. Verify the emergency kill switch against an active voice session. Use mocks or replay for automated model tests.
2. Verify the restricted candidate by digest. Disable loopback origin exceptions on the public candidate, configure exact public HTTPS origins, and verify the public route set through the restricted service. Confirm signed sessions, CSRF, tenant isolation, explicit on-screen approval, private evidence, and private sandbox IAM.
3. Verify the configured visitor quota has capacity and the manual voice protocol is signed off. Keep minimum instances at zero and remove temporary Cloud Run traffic tags. Merge PR #1 to `main` after the required checks. Verify the merged tree and deployed provenance before opening access.
4. Route the main service to the verified public candidate. Grant anonymous invocation on the main service only. Use an unauthenticated browser to verify that the visitor enters text and voice without an access code, can use the synthetic sandbox, and cannot perform external writes. Verify the sandbox edge returns `403` and debug routes are unavailable. Use a human mic check for native live voice.

## Rollback

The previous known-good private revision is `causecall-staging-00006-wqr`, digest `sha256:b584ebf135201e1e3d6e759328661741d7d3bd5a37f34df01f99d35560cff707`. For a public rollback, first revoke the public IAM binding if present. Then route all traffic back to the verified private revision. Keep Firestore records and private evidence intact.

```powershell
gcloud.cmd run services remove-iam-policy-binding causecall-staging --project=causecall --region=asia-south1 `
  --member=allUsers --role=roles/run.invoker
gcloud.cmd run services update-traffic causecall-staging --project=causecall --region=asia-south1 `
  --to-revisions=causecall-staging-00006-wqr=100
```

Verify the routed revision and image digest, authenticated `/readyz`, anonymous `403` at both service edges, and the absence of any manual-voice tag. Existing WebSockets can outlive traffic reassignment. Treat their immediate termination as a separate required verification.
