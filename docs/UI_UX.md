# UI/UX specification
## Design direction
CauseCall: “Every incident has a cause. Just ask.” Quiet, professional enterprise product; conversation-first, evidence on demand, no decorative command center. Reference interaction patterns: chat simplicity, compact task list and inspector; do not copy proprietary branding. Existing React/Tailwind, shadcn/Radix components if compatible, Lucide. Prefer existing components over wholesale library migration.

## Layout (desktop >=1024px)
```
┌ CauseCall | Live sandbox · connection status · help/account ┐
│ Workspace │ Conversation / incident header │ Evidence drawer │
│ Incidents │ selected incident + status     │ logs / exact SHA │
│ Sandbox   │ actual streamed steps          │ runbook / diff   │
│           │ result + proposed action       │ external receipts│
│           │ voice/text composer + cancel   │ retest / audit   │
└───────────┴────────────────────────────────┴─────────────────┘
```
Left rail 200–240px, center flexible, inspector 320–380px collapsible. Mobile: single column, nav sheet, evidence bottom sheet, sticky composer that respects keyboard and safe area; no horizontal scroll. Keep main content clear and show actual state, not animated fictitious progress.

## Three screens
1. **Workspace**: initial shell with concise example and prominent Try sandbox; recent incidents and selected resource, actual live events, evidence cards, verified/qualified/abstain labels, one composer with microphone, text, stop, attachments if retained. Evidence inspector jumps to source, code diff or receipt. Approval card shows immutable canonical details, revision, expiry, approve/edit/reject. Edit invalidates old card. Unknown action state displays reconciliation status. Retest result before/after and close status.
2. **Incidents**: filter by status/severity/owner, timeline, actual trace/creation time, open workspace. Empty state with sandbox CTA, no fake incidents. Verified historical resolution available; distinguish stale.
3. **Sandbox**: clear synthetic data banner; transaction form, clock/defect case, execute, result, trace/incident link. Allow varying input. Bad/fixed revision label; fixed selection only through governed flow. Show regression result and actual ledger record. Reset only scoped disposable data with explicit confirmation, no destructive global reset.

## Voice mode
Compact state: Ready → Connecting → Listening → Investigating → Speaking → Awaiting approval → Reconnecting / Error / Stopped. Waveform reflects real audio level only. Live captions if available, text equivalent, clear language behavior, mute/stop. Mic denied → instructions + text fallback; interruption visibly stops playback and invalidates pending stale action; show transcript correction before action confirmation. Native provider mode label; fallback not represented as native. Explain raw audio provider boundary; synthetic-only warning.

## Design tokens
Canvas #10151E, surface #18212E, accent #6366F1 (use lighter foreground as necessary for contrast), success #22C55E, warning #F59E0B, danger #EF4444; light theme analogous accessible palette. Geist/Inter/system font, 14–16px body, 12–13px metadata, 20–24px page title, 8px grid, 8–12px radii, no excess shadows/gradients. Motion 120–180ms and respect prefers-reduced-motion. Verify WCAG AA contrast rather than assume tokens meet it. Severity uses label and icon, not color alone.

## Error and accessibility acceptance
Shell renders before health check; bounded skeleton or loading with cancel/retry, no indefinite spinner. Fresh network/mic failure, provider unavailable, empty data, stale approval, partial external action, reconnect all have visible states. Keyboard tab/focus, accessible labels, aria-live polite status (avoid reading every audio frame), dialog focus return, 44px touch target where practical. Test 360x800, 768x1024, 1440x900; actual browser screenshots and no console errors. Use real data in screenshots; no mock verdict in production mode. Reuse ProofModal, EvidenceCardItem, TimelineStream, AuditDrawer; replace dashboard and misleading defaults.
