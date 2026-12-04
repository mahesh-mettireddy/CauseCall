# Parallel implementation using Google Antigravity (IDE or CLI)
## Setup
Open the local `causecall` folder with the full `docs/` pack in Antigravity IDE/App, or use installed Antigravity CLI from workspace root. Confirm installed version, authentication, quota and available slash commands via help/menu; don't assume a specific model or paid capability. Google documents isolated Git worktrees and subagents in App/CLI/IDE; feature availability can depend on version/plan. Prefer IDE/App with native agent manager for operator visibility, CLI if worktree/agent features available. Do not run IDE and CLI concurrently editing same checkout.

References: https://antigravity.google/docs/ide/overview/ ; https://antigravity.google/docs/subagents ; https://antigravity.google/docs/dynamic-workflows/ ; https://antigravity.google/docs/slash-commands/ .

## One-prompt execution
Paste `docs/prompt.md` into the lead agent and approve normal local actions; configure credentials outside chat. Lead reads all docs, creates repo and baseline, freezes contracts, then delegates workstreams A/B/C/D with isolated worktrees. Use native subagents in branch/worktree mode if available; `/run-workflow` is a documented option for parallel/pipeline orchestration, inspect the generated plan before running. `/agents` may show active agents; use only commands exposed by your installation. Do not assume background or CLI command features exist. If not available, use manual terminal/IDE sessions on separate worktrees and same handoff template; serial fallback if RAM/quota tight.

## Worktree example (shell, after baseline exists)
```
git switch -c integration/causecall
git worktree add ../causecall-a -b feat/sandbox HEAD
git worktree add ../causecall-b -b feat/workflow HEAD
git worktree add ../causecall-c -b feat/voice-ui HEAD
git worktree add ../causecall-d -b test/release HEAD
```
Do not use these paths if they exist; inspect and choose safe unique directories. Each worker reads docs and frozen contract, writes only owned files, uses own venv/build output/ports, never touches lead branch, never deploys or publishes. No destructive git commands, no force push, no broad credentials. Lead integrates via reviewed commits/cherry-pick or merge, resolves dependency/router conflicts centrally, reruns tests. Keep workspace clean. Avoid duplicate installs where safe using shared package cache (not writable shared build output). Allocate port sets (e.g. main 8080, sandbox 8081, UI 5173; worker ports 8180/8280/8380) and use disposable test DB namespaces.

## Worker prompt template
“You are workstream <A/B/C/D> in CauseCall. Read README, your task spec, frozen API contracts, SECURITY, EVALUATION, REJECTION_REGRESSION. Work only on assigned paths. Do not alter shared contracts/locks without lead review. Implement real code and tests; fixtures only in tests. Run targeted tests and record exact commands, exits, file diff and unresolved blockers. Commit only your owned changes, report SHA. No pushes/deployments/credential edits. If prerequisite is absent, create contract test or clearly blocked integration, do not fake success.”

## Model/time optimization
Use available fast Gemini model for mechanical file changes, generated types and docs; stronger reasoning for coordinator, security, integration and fresh-context Goldfish. Reuse context via concise docs and task packets rather than re-reading repository for each agent. Cap parallelism to actual machine RAM and quota. Keep one writer for dependencies, router and state contract. Avoid repeated whole-suite runs per worker; targeted checks per commit, full suite at integration gates. One final browser reviewer sees deployed application, not just source.

## EGM
Official project: https://github.com/google/elephant-goldfish-model ; installation and current harness support verify at https://github.com/google/elephant-goldfish-model/blob/main/docs/harnesses.md . README documents `agy plugin install https://github.com/google/elephant-goldfish-model` for compatible CLI; inspect installation/help first. App may offer plugin install. Use `/egm-review` if installed and supported. Fresh-context reviewers must be verifiably isolated. If unavailable, manual separate clean sessions are a reviewer workaround, not a claim official EGM executed. Do not bypass required user permissions. See ELEPHANT_GOLDFISH.md.
