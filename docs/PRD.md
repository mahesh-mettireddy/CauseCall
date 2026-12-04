# Product requirements (PRD)
## Problem / opportunity
On-call engineers spend time correlating incident claims with logs, code, deployment history and runbooks; disconnected dashboards and regional language barriers delay handoffs. The earlier TriagePilot was rejected because judges saw a monitoring dashboard, largely simulated workflows and a stuck loading screen. CauseCall must make the operational workflow independently usable and verifiable.

## Users and jobs
- On-call SRE/production support analyst: find what failed and why, prioritize, assign and verify recovery without switching interfaces.
- Field engineer: speak naturally in English/Hindi/Telugu or mixed speech, interrupt, correct parameters, approve exact proposed actions.
- Incident lead: review source-backed conclusions, owner, status, external ticket/PR and resolution record.
- Judge: open the public demo in a fresh browser, run a synthetic transaction, experience native voice, see real evidence and verify actual external changes without relying on the developer.

## Promise and differentiation
Voice is a control surface, not a narration layer. The agent knows the selected incident, presents structured evidence artifacts, proposes actions, requests explicit confirmation and proves resolution through a retest. Existing TriagePilot deterministic verification, abstention and audit are the differentiator. Avoid a generic Q&A assistant, an agent count competition or autonomous production mutation.

## Success outcomes
P0: one reproducible cutoff/timezone defect from an executable transfer sandbox; live logs and exact deployed Git SHA; genuine investigation, multilingual barge-in, spoken read-back, approved GitHub and Jira actions, restricted remediation PR, actual before/after retest; accessible cloud deployment and Gemini Enterprise invocation; reliable failure behavior. P1: verified memory retrieval, small Chroma runbook cache, contextual evidence graph, handover report, second scenario. P2: multi-domain onboarding, arbitrary remediation generation, screen streaming, broad RBAC administration, high-scale infrastructure. P1 can be simplified but proposal commitments must be labeled honestly if not delivered.

## Product journey
Landing shows a usable workspace and explicit “Try sandbox” CTA, no loading gate. Create a new isolated demo session, run a transaction against the defective revision, receive an incident and open investigation. Ask by voice or text, see actual logs/commit/runbook, correct proposed severity/owner, review exact actions, confirm, see external receipts, run tests against fixed revision, verify same business input succeeds, close and save a verified resolution. Reopen on contradictory evidence. Read-only guest exploration; reviewer access requires bounded scoped demo authorization for writes. Show partial failure, abstention, retry and recovery as first-class experiences.

## Product boundaries
Synthetic accounts only; no real money, no customer or employer code/data. Prototype uses known seeded defects and reviewed fixed revisions, clearly disclosed. No claim of arbitrary self-healing, guaranteed security, 22 verified languages, universal low latency or realized financial savings. The app should visibly distinguish live, local/offline, failed, pending and verified states. Production adoption would require proper SSO, tenant isolation review, independent security assessment and operational approvals.

## Measures
Record first UI usable time, first audio latency, interruption playback stop, investigation time, end-to-end detection-to-verified-resolution, human approval wait, evidence validity and action duplication. Targets in SRD are aspirational and must be reported with sample sizes/conditions. Compare measured manual baseline using same inputs and resolution criteria; do not report cost savings or MTTR improvements without observations.

## Release criteria
All P0 and rejection-regression gates demonstrated on deployed revision, no unresolved critical/high security defects or silent fallbacks. Missing provider access is a blocker, not a reason to misrepresent. Evidence and limitations visible in README/submission. Keep the original proposal name in attribution: CauseCall (evolution of TriagePilot Voice), Team LeoForge.
