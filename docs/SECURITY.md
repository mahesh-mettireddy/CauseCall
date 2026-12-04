# Threat model and security gates
## Trust boundaries
Browser/voice and A2A caller → authenticated gateway → scoped tools → external providers/sandbox; Firestore and provider credentials are backend-only. Logs, tickets, source code, runbooks and transcripts are untrusted. Separate synthetic tenant per demo session. Public shell does not mean public unrestricted actions. A reviewer receives a bounded session/access code or other authenticated method; restrict quotas, targets and duration. No real customer data or employer IP.

| Threat | Required mitigation / test |
|---|---|
| Cross-tenant IDOR | Server-resolved tenant from identity; every lookup and tool scope checked; test guessed IDs, SSE, WebSocket, A2A, MCP. |
| Prompt injection | Treat content as data; structured tool schemas and limits; adversarial log/runbook instructions cannot authorize writes or leak context. |
| Stale approval / replay | Hash exact canonical payload + revision + scope; server challenge, expiry, single use, new readback on edit; replay/interrupt races tested. |
| Double effect / unknown outcome | Atomic operation reservation, marker and per-effect ledger, provider GET verification; timeout reconciliation; no blind retry. |
| Model/tool abuse | Read/propose-only model interfaces, separate authorized executor; tool deadline, quota, max tool count, no arbitrary SQL/shell. |
| Git/path/SSRF | Repo/project/host allowlists, normalized paths, no traversal, reject private/metadata/redirect targets and validate DNS resolution if URL fetching enabled; disable generic URL connector for demo if not necessary. |
| Arbitrary code execution | Isolated trusted sandbox artifacts, no hot-reloading user files in API process, no writable shared source mount in hosted environment, no production merge. |
| Secrets/PII | Secret Manager/ADC; .env ignored; scan history and builds; redact model text/logs using existing regex+Presidio with explicit availability; don't send raw sensitive audio. Native audio provider receives unredacted speech, disclose. |
| Cost abuse | Quotas per session/user/IP where appropriate, max session/audio size/duration, model budget and stop switch; backend auth, rate limits, max instances. |
| CSRF / websocket abuse | Secure HttpOnly SameSite cookies or scoped token, CSRF check for mutations, strict Origin allowlist, TLS, bounded input and queues; no wildcard credentialed CORS. |
| Audit manipulation | Append redacted hash chain, verify chain and operation receipts, restrict writer permissions; not tamper-proof if privileged storage compromised. |
| Dependency/supply chain | Pin SDKs, inspect licences, scan with available tooling, verify images and source SHA; no unreviewed scripts/sidecars. |
| Public reset/admin | Disable legacy global edit/reset/demo endpoints externally; scope disposable data and confirm destructive operations. |

## Release gates
No unresolved critical/high issue, no unauthorized external write, no cross-tenant leakage, no secrets in repo or client, no arbitrary code execution, no indefinite loading. Test concurrent approval and failure after provider accepts before ledger records. Missing auth or write scope means disable write endpoints and no-go for full demo. Voice biometric authentication is not implemented; spoken approval is confirmation within an authenticated session, not proof of identity. Verify deterministic action content visually and via read-back, reject ambiguous voice. Document residual limitations: redaction coverage, demo identity, dependency trust, provider audio, benchmark limits. Production-grade security is not claimed.
