# Rejection regression — hard release blockers
## Authoritative feedback
11 November 2026, 18:29 IST, Hack2skill Support Experience Manager (ticket 74049), Google Cloud AI Builder Cup 2026, source: https://mail.google.com/mail/u/0/#all/1a1cab0de2119a5c . Judge observations: product appeared more like command centre/monitoring dashboard, limited interaction; incident workflows largely simulated; prototype stuck on loading screen. Recommendation: functional end-to-end actual detection, analysis, prioritization, assignment and resolution. No individual score supplied; don't infer other reasons.

4 December 2026 Gemini selection feedback: https://mail.google.com/mail/u/0/#all/1a23ffbd21731cd5 . Judges praised architecture and requested live end-to-end triage in noisy conditions, Hinglish/Tenglish interruptions, pinned Git/Jira state changes after spoken read-back, measured MTTR and latency.

| Gate | Reject if | Required proof |
|---|---|---|
| R1 Interaction | Dashboard/canned controls with no actual user workflow | T02,T03,T07,T23: judge runs variable transaction, investigates conversationally, edits and approves action, sees real state. |
| R2 Working implementation | Replay evidence, local ledger presented as remote, PR presented as resolved | T02,T09,T10,T21: actual target logs/trace/SHA, provider receipt GET, approved fixed revision actual regression. Disclose intentionally seeded defect and known fix. |
| R3 Accessibility/stability | Loading screen persists, required manual developer intervention | T15,T19,T23: external incognito, second device/network, cold/warm, timeout/recovery, ready UI. |
| R4 Native voice | Scripted/synthetic-only or STT/TTS labeled native | T05,T06 real human noisy mixed-language tests, interruption changes revision. |
| R5 Governed state changes | Stale/duplicate/unauthorized mutation, fake Jira | T07,T08,T09: canonical read-back and external GET, atomic consume + reconciliation. |
| R6 Measured outcomes | Estimated cost/ROI as actual, one run called MTTR population | T14,T22 performance samples and manual baseline disclosed. |
| R7 Gemini Enterprise | Gemini API or local A2A alone labeled Enterprise | T13 actual registration and invocation evidence. |

Strict judge rule: a single critical R1–R3 failure means reject even if tests/architecture are impressive. No substitution with video alone. R4–R7 are P0 full-proposal gates. If access unavailable, document precise blocker and reduced scope; never award PASS. A fresh reviewer receives only public URL, minimal credentials and task card, not a walkthrough of hidden controls; observe their attempt. Keep links live through judging and verify periodically within credits.
