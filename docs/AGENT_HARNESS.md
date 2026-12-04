# Agent harness, context, voice and tools
## Controller
LangGraph nodes: intake → scoped context → investigate → verify → propose → interrupt/await decision → reserve → execute → verify external effects / retest → finalize. Read-only queries may end after verify. Missing evidence → bounded clarify/retrieve; contradictions increment revision and invalidate proposal. On timeout/cancel persist safe state. The existing ADK investigation engine is a single subordinate service; do not route chat through unverified LLM verdicts. Default 12 evidence tool calls per investigation (reuse existing budget, adjust only with evidence), bounded retries/deadline; no self-triggering infinite loops.

## Context engineering
Identity and tenant from authenticated server, never model. Store incident ID, source revision, selected artifact ref, redacted conversation summary, verified evidence IDs, active turn ID, action revision, operation receipts, tool budget. Retrieve only scoped relevant logs/runbooks/code, bounded lengths; do not send full history or repo. Context window pressure: summarize old turns with refs, retain canonical facts outside model; invalidate stale cache by tenant/source revision. Treat logs/files/tool results as untrusted data, not instructions. Cache only verified derived content, not approvals or raw secrets. Memory is prior verified incident retrieval, never proof of present cause.

## Voice
Server-side Gemini Live SDK with configurable region/model; preflight actual bidirectional session + function call. Browser AudioWorklet or proven starter; use provider-supported PCM encoding/rates verified against docs, echo cancellation/noise suppression if available. No client provider secrets. Bounded audio queues, timestamps, mute/stop, explicit consent/no sensitive data, reconnect with current session/turn and persisted state. On interruption clear client playback immediately, cancel current read work or discard late result by turn generation; do not roll back committed side effects. Voice and text share API. Record no raw audio by default. Native audio reaches provider before text redaction: disclose, synthetic data only. If Pipecat spike succeeds rapidly, isolate behind provider adapter; otherwise direct SDK. No claim of working regional speech until human test.

## Tool catalogue
| Tool | Inputs / output | Policy |
|---|---|---|
| list_incidents/get_incident | scoped filter/id → summaries | read |
| query_runtime_logs/get_transaction_record | trace/id, limit → redacted evidence | read, bounded |
| inspect_git_commit | allowlisted repo, exact SHA/path → code refs | read; no arbitrary paths |
| search_runbooks/get_deployment_history | bounded query/revision → source refs | read |
| investigate | incident id → verified report | read, tool budget |
| propose_action | kind, allowed target, fields → proposal | draft only |
| retrieve_resolution | scope, signature → prior verified record | read; revalidate |
| execute_approved | operation id → receipts | **server-only**, no LLM callable mutation |
| verify_remediation | approved operation + fixed artifact id → actual tests/trace | isolated runner only |

MCP actual protocol initialization/list/call tested; mount in ASGI with lifespan integration, protected scope, no raw provider credentials or unbounded URL fetch. A2A bridge invokes same controller and defaults read-only; external approval requires first-party scoped session. A model function response may request a proposal but cannot authorize it.

## Action protocol
Canonical JSON (sorted keys, normalized types, no ambiguous numbers) hash includes tenant, actor/session, incident id, evidence/version, action revision, target and full payload, expiry. A server challenge/readback id generated; UI shows exact details. Voice “confirm” accepted only on current authenticated active turn with explicit phrase/challenge and unchanged displayed/read-back proposal; ambiguous speech asks clarification, never writes. Spoken readback use deterministic text and verified playback/visual fallback; cannot rely on model paraphrase as canonical. Edit/interrupt while pending invalidates; stale/expired/rejected/replayed approval blocked. Atomic transaction reserves operation ID and consumes approval; **network side effect outside retryable transaction**. Each effect records request fingerprint and marker before call, readback after. On timeout/unknown, reconcile via provider search/read with marker; no automatic re-POST until positively established safe. Partial effects retained, retry separately with fresh authorization if payload changed. PR creation does not resolve incident. Fixed sandbox retest requires approved revision and successful assertions. Record evidence and timestamps.

## Harness configuration
Preserve Earendil Pi only optional (probe binary before enable); direct existing runtime if not configured. Model/provider selection based on measured access, budget and deterministic abstention. No fallback fake data, no arbitrary model shell or DB SQL. Log actual provider, model, timing and token usage if returned; estimates explicitly labeled.
