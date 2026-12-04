# Technical requirements (TRD)
## Implementation stack
Retain existing Python/FastAPI/Pydantic, ADK, React/TypeScript/Vite and lockfiles where compatible. Add `google-genai` Live SDK (existing dependency, verify version), LangGraph, official MCP Python SDK, Presidio analyzer/anonymizer and selected language model when configured; Chroma optional. Use Firestore server SDK and local stdlib SQLite. Use existing Vitest/Playwright if present or minimal Playwright install. Pin versions after compatibility spike; do not guess the latest model ID or install every optional dependency. Inspect package licences. Node/Python commands must match actual lockfiles.

## Suggested repository layout (adapt existing paths rather than moving everything)
```
causecall/
  docs/                      # this handoff, then as-built evidence
  api/                       # existing FastAPI; add voice_live, incidents, actions, mcp
  engine/                    # imported core; targeted security/correctness repairs
  causecall/                 # thin new application modules
    workflow.py               # LangGraph controller
    state.py / store.py       # canonical state and transaction interface
    action_service.py        # single authorization + executor/reconcile
    voice_gateway.py         # Live SDK/provider adapter
    tool_registry.py         # typed MCP + local dispatch
    integrations/            # GitHub/Jira/sandbox clients
  transfers-demo-app/        # isolated service, instrumented and tested
  ui/src/                    # existing components + new workspace
  eval/ evals/                # imported regression + new suites
  tests/                     # contract/integration tests if not under eval/
  scripts/                   # preflight, local, cloud, smoke, teardown, evidence
  .github/workflows/         # tests/build, deployment optional manual trigger
  Dockerfile docker-compose.yml .env.example .gitignore LICENSE NOTICE README.md
```

## Interfaces
`InvestigationService.run(incident_ref, actor, scoped_context, budget) -> verified report`; adapt `engine/orchestrator.py`, never reimplement its math. `ToolRegistry.invoke(name,args,actor,incident,turn) -> typed result`; validate scope again inside adapter. `ActionService.propose/approve/execute/reconcile` using durable CAS. `SandboxClient.execute_transaction/get_trace/get_revision/run_regression` over authenticated private service. `StateStore` implements atomic compare-and-set, event append, operation reservation and query. `VoiceProvider` handles audio chunks, transcripts, tool callbacks, cancellation and reconnect; model has read/proposal tools only, confirmation is verified at server. See API_DATA_CONTRACTS.md for contracts.

## Build mechanics
Start with pinned source in independent Git repo; preserve MIT notices. Run baseline `pytest -q` and UI `npm ci && npm run build` from actual directories. Use Python venv and pip/uv lock after dependency resolution; install optional heavy providers only behind explicit extras. Compose must boot cleanly with local test mode and synthetic sandbox. Real Gemini/GitHub/Jira runs use environment configuration; local fixture mode visibly marked and never used as live evidence. Docker nonroot where practical, reproducible image label source SHA; health/readiness separated; static shell does not wait for model. Use timeouts, bounded queues, sanitized error IDs and structured logs.

## Contracts to freeze before parallel editing
Endpoint/event schemas, identity/session model, incident states, approval operation status, sandbox request/response and artifact catalogue. Coordinator commits shared interfaces first; workstreams own different files; interface change requires coordinator approval and contract test. No competing edits to dependency lock or shared API router. Version breaking changes explicitly.
