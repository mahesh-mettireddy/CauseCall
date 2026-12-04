# API, event and storage contracts (proposal)
Freeze a minimal version before parallel build; actual OpenAPI and TS types generated/checked in CI. Existing endpoints may remain for backward-compatible tests but must share auth and domain service. All identifiers opaque; caller scope from server session. JSON ISO-8601 UTC timestamps, explicit units, integer minor currency units (sandbox), safe error codes. Never include provider token or raw audio in logs.

## REST / realtime
| Endpoint | Request / response semantics |
|---|---|
| GET /healthz | liveness only, no provider calls |
| GET /readyz | bounded dependency status: core/live/enterprise/github/jira, no secrets; HTTP 503 for required unavailable dependency, UI still loads |
| POST /api/demo/session | authorized bounded reviewer session; sandbox scope; expiry; no unlimited anonymous model calls |
| POST /api/sandbox/transactions | amount_minor, transfer_type, clock_case, idempotency_key → transaction/trace/revision/status, linked incident on actual failure |
| GET /api/incidents | bounded scoped cursor/filters → records |
| GET /api/incidents/{id} | current state, evidence, proposals, receipts |
| POST /api/incidents/{id}/turns | message, selected_artifact_id?, expected_revision, client_request_id → turn_id + accepted status |
| GET /api/incidents/{id}/events | SSE with Last-Event-ID replay, scoped durable sequence; heartbeat, finite terminal states |
| WS /api/voice/live | authenticated scoped session, negotiated PCM, binary audio + typed JSON control/events; max duration/bytes; origin check |
| POST /api/incidents/{id}/proposals | action kind + fields + expected revision → canonical draft/hash/challenge; no effects |
| POST /api/proposals/{id}/decision | approve/reject/edit + challenge + expected revision/hash, request ID → operation status; edit creates new proposal, not approval |
| GET /api/operations/{id} | per-effect status and verified receipts |
| POST /api/incidents/{id}/verify | approved operation reference, reviewed fixed artifact → bounded regression run; require authorization |
| GET /api/incidents/{id}/audit | scoped redacted audit entries/verification |
| /mcp | authenticated Streamable HTTP MCP; protocol handshake/list/call |
| A2A agent card + message endpoint | use current verified protocol path/schema; read-only scoped invocation from Gemini Enterprise |

## Event envelope
```
{ "schema_version":1, "event_id":"opaque", "seq":12,
  "incident_id":"opaque", "turn_id":"opaque", "revision":3,
  "ts":"ISO8601Z", "type":"evidence_verified", "payload":{} }
```
Types: turn_started, transcript_partial/final, tool_started/completed/failed, evidence_verified/rejected, report_ready, proposal_ready/invalidated, decision_recorded, operation_reserved, effect_pending/verified/unknown/failed, regression_started/completed, incident_resolved/reopened, turn_cancelled, error. UI ignores stale turn/revision events except persisted historical receipts. Live audio binary transport separate; no fake streaming. `artifact_kind` enum: evidence_card, log_excerpt, code_diff, runbook, action_preview, external_receipt, regression_result, timeline. Validate structured fields, sanitize links/text; unknown type renders safe text.

## Storage
Firestore paths `tenants/{tenant}/incidents/{incident}`, subcollections evidence/events/proposals/operations; separate session quotas, verified knowledge records. Local SQLite tables equivalent with FK/unique constraints. `Incident`: id, tenant, actor, trace, bad_sha, status, revision, severity, owner, detected_at, resolved_at, verified_report_ref. `Evidence`: source_kind, source_id, sha/version, location/lines, digest, redacted excerpt, verification_level. `Proposal`: id, incident_revision, action_revision, canonical_payload, hash, challenge_hash, actor/session, expires_at, status. `Operation`: id, unique approval_id/request marker, effects[], lease/status, attempts, timestamps, receipts. `Receipt`: provider, external_id, verified URL, payload digest, observed_at, status. `Verification`: exact fixed SHA/image, input fingerprint, tests, before/after trace/result. Event sequence atomically allocated; redact audit payloads. Store no raw speech or secrets.

## Error behavior
400 invalid, 401 auth, 403 scope/policy, 409 stale revision/duplicate mismatch, 413 size, 429 quota, 503 dependency unavailable, 504 deadline. Safe message + trace ID + retryability. Unknown external outcome uses explicit status (not generic retry button). Client must not fabricate success or infer resolved from HTTP 200. SSE reconnect replays after last sequence; if gap, fetch snapshot. WebSocket disconnect cancels ephemeral speech but does not delete committed operation.
