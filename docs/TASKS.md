# CauseCall Implementation Task Tracker

| Task | Description | Owner | Branch / Worktree | Status | Commit / Evidence |
|---|---|---|---|---|---|
| T01 | Clone & import pinned TriagePilot `6b01dab`, preserve MIT `LICENSE` + `NOTICE` + `docs/` | Lead | `main` | DONE | `30bd903` |
| T02 | Setup `.venv`, run baseline `pytest -q` (270/270) and UI `npm ci && npm run build` | Lead | `main` | DONE | `evidence/PREFLIGHT.md` |
| T03 | Preflight CLI, ADC, GCP billing, Vertex/Live, GitHub, Jira, Docker, EGM | Lead | `main` | DONE (Cloud/Jira blocked on operator prereqs) | `evidence/PREFLIGHT.md` |
| T04 | Install core SDKs (`langgraph`, `mcp`, `tzdata`) & freeze shared typed contracts (`causecall/contracts.py`, `ui/src/contracts.ts`) | Lead | `integration/causecall` | IN_PROGRESS | — |
| T05 | Isolated `transfers-demo-app` HTTP service, persistent synthetic SQLite ledger, deterministic clock, bad/fixed artifacts, structured logs | Stream A | `feat/sandbox` | PENDING | — |
| T06 | Read-side sandbox HTTP client & `live_adapter` evidence integration + tests | Stream A | `feat/sandbox` | PENDING | — |
| T07 | Durable transactional store (SQLite local + Firestore hosted) with CAS, event sequence, operation ledger | Stream B | `feat/workflow` | PENDING | — |
| T08 | Thin LangGraph controller wrapping `InvestigationManager` + unified chat/voice/A2A investigation service | Stream B | `feat/workflow` | PENDING | — |
| T09 | Real Streamable HTTP `/mcp` server mount + scoped tool registry | Stream B | `feat/workflow` | PENDING | — |
| T10 | Canonical action proposal, challenge, single-use approval, edit-invalidates, reconciliation engine | Stream B | `feat/workflow` | PENDING | — |
| T11 | Real GitHub issue/PR & Jira REST client with GET readback verification (no fake local fallback as remote success) | Stream B | `feat/workflow` | PENDING | — |
| T12 | Native Gemini Live WebSocket gateway + AudioWorklet/PCM + barge-in turn cancellation + labeled fallback | Stream C | `feat/voice-ui` | PENDING | — |
| T13 | Three-view accessible UI (Workspace, Incidents, Sandbox), immediate shell, typed artifact cards, approval modal | Stream C | `feat/voice-ui` | PENDING | — |
| T14 | Integrate A + B + C onto `integration/causecall`, wire unified router & auth middleware | Lead | `integration/causecall` | PENDING | — |
| T15 | Actual bad/fixed remediation PR flow & same-input regression verification gate before incident closure | Stream B/Lead | `integration/causecall` | PENDING | — |
| T16 | Contract, security/adversarial, Playwright UI responsiveness, Docker/Compose, and full regression suites | Stream D | `test/release` | PENDING | — |
| T17 | Secret/licence scan & push independent GitHub repo `mahesh-mettireddy/causecall` | Lead | `main` | PENDING | — |
| T18 | Deploy `causecall-sandbox` (private) & `causecall` (public shell + auth) to GCP Cloud Run + Secret Manager + Firestore | Lead/D | `main` | PENDING | — |
| T19 | Register A2A agent in Gemini Enterprise and verify invocation | Lead | `main` | PENDING | — |
| T20 | End-to-end deployed smoke & incognito/second-network checks | Stream D | `main` | PENDING | — |
| T21 | Independent fresh-context Elephant–Goldfish review (`evidence/EGM_REVIEW.md`), fixes, and final `evidence/RELEASE_VERDICT.md` + handoff | Lead / EGM | `main` | PENDING | — |
