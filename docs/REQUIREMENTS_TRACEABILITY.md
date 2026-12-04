# Requirements traceability and proposal coverage
Source: submitted 12-page TriagePilot Voice deck (pages 2–11), Dec 4 feedback and Nov 11 rejection. Design mapping only; final builder marks PASS/FAIL/BLOCKED/SKIPPED with evidence. The original deck includes targets not measured. IDs refer to FRD/SRD/EVALUATION.

| Source commitment | Design / requirement | Proof / gate |
|---|---|---|
| p2–4 native audio-to-audio, multilingual | Live SDK, F06/S04 | T05 |
| p2–5 barge-in / code switch | turn revision, F07 | T06 |
| p3–5 cross-language evidence and runbooks | F03–F05/F16, existing tools | T03/T04/T16 |
| p3–4 proof exact Git SHA/log trace | F04–F05 | T02/T03/T04 |
| p3–5 action-oriented incident lifecycle | F01/F02/F09/F11 | T02/T09/T10 |
| p4–5 spoken read-back hash gate | F08, S06 | T06/T07/T08 |
| p4–5 real GitHub/Jira writes and rollback PR | F09/F10 | T09/T10 |
| p4 acoustic resilience | F06/S04 | T05 noisy conditions |
| p4–9 Presidio / audit | S09/F14 | T14/T18; disclose raw audio |
| p6 wireframe | UI_UX, F15/F17 | T20/T23 |
| p7–9 LangGraph | thin controller F03/F12 | T03/T11 |
| p7–9 MCP parallel retrieval | F13 + reused ADK | T12/T03 |
| p7–9 Chroma cache | F16 P1, scoped rebuildable cache | T16; if absent disclose |
| p7–9 FastAPI Cloud Run | S02/S03 | T15/T19 |
| p7–10 Cloud SQL/SQLite audit | Firestore hosted + SQLite local (ADR06) | T11/T14; explicit deviation |
| p9 Gemini Enterprise connectors | F13 actual A2A registration/invocation; versioned runbook retrieval | T13; if connector not used disclose actual path |
| p10 cost and credit | S11 | T22 actual eligible usage; no guaranteed cost |
| p11 business impact/40–60% faster | PRD, measured comparison | T14; estimates not claimed as measured |
| Nov 11 dashboard, simulated, stuck loading | R1–R3 | T23, T02/T10/T15 |
| Dec 4 noisy mixed speech, pinned Git/Jira, MTTR | R4–R6 | T05/T06/T09/T14 |

## Release evidence convention
For each line add `status`, exact commit, test output path and observed result. Missing evidence is BLOCKED, not PASS. P0 requires actual deployed verification. Deviation log must include why, impact and what was actually delivered. No unsupported production ROI or security claims.
