# CauseCall Manual Voice Evaluation Protocol & Operator Checklist

**Current Status:** `PENDING_MANUAL`  
**Protocol Version:** 1.0.0  
**Target Environment:** Local / Staging Live Voice Gateway (`/ws/live`, `/api/live/stream`)  
**Evaluation Scope:** Multilingual Real-Time Voice, Barge-in Handling, Acoustic Robustness, Maker-Checker Governance, and Disconnection Fallbacks.

## Observed staging retest on 5 December 2026

- The operator confirmed successful English, Hindi, and Telugu live interactions and a follow-up in the same conversation with the incident attached.
- The staging workspace visibly streamed a Telugu reply for a synthetic transfer-cutoff incident. The operator confirmed the flow worked.
- These observations establish functional behavior. Formal sign-off still requires the prescribed utterances, identity checks, timestamps, and case-level metrics. All formal items without complete evidence retain `PENDING_MANUAL`.
- The next operator session should cover Hinglish and Tenglish, background noise, mid-reply interruption and playback-stop timing, and spoken remediation read-back followed by on-screen approval. Record each case separately using the matrix below.

---

## 1. Executive Summary & Status

Automated unit tests and headless replay suites verify deterministic graph invariants and schema contracts. However, real-time voice interactions require empirical human-in-the-loop evaluation to ensure acoustic intelligibility, low-latency conversational turn-taking, strict adherence to maker-checker gates, and graceful degradation under challenging field conditions.

This document prescribes the standardized protocol for human testers and evaluation operators. All tests in this catalog carry an explicit baseline status of **`PENDING_MANUAL`** until an operator executes the trial, records acoustic metrics, and uploads signed evidence to `evidence/voice/`.

> [!IMPORTANT]
> **Zero Synthetic Substitution:** Under no circumstances may canned or synthetic audio recordings be substituted for the 15 manual voice test cases specified herein. Every manual test case must be evaluated using a live human operator speaking into a physical microphone.

---

## 2. Latency Instrumentation Timeline & Telemetry

To eliminate subjective timing claims, every voice evaluation session logs high-precision timestamps across the entire turn lifecycle. Operators and automated telemetry collectors capture the following **9 required latency instrumentation fields**:

```
[User Speaking] ──(1: end_of_speech)
                         │
                         ├──► (2: first_ack)           [Server receives chunk, begins streaming ACK]
                         │
                         ├──► (3: first_tool)          [First tool dispatched by ADK coordinator]
                         │
                         ├──► (4: verified_answer)     [Verification engine outputs supported claim]
                         │
                         └──► (5: playback_start)      [Client audio output begins rendering audio]
                                     │
   [User Interrupts / Speaks Over]   ▼
                         (6: interruption_detected)    [VAD / acoustic energy triggers barge-in]
                                     │
                                     └──► (7: playback_stop)       [Client speaker silenced; buffer flushed]
                                     │
   [Human Steers Investigation]      ▼
                         (8: revision_change)          [Report invalidated; revision incremented]
                                     │
   [Maker-Checker Decision]          ▼
                         (9: final_outcome)            [APPROVED, REJECTED, or ABSTAIN logged]
```

### Required Telemetry Fields Definition

| # | Telemetry Field | Emitting Component | Definition & Measurement Point | Target SLA |
|---|---|---|---|---|
| 1 | `end_of_speech` | Client VAD / Audio Worklet | Wall-clock timestamp when client-side VAD detects speaker silence (>300ms pause) terminating user utterance. | Baseline t0 |
| 2 | `first_ack` | Live Gateway (Server) | Timestamp when server emits the first audio chunk or initial acknowledgement token back to client. | < 600 ms from t0 |
| 3 | `first_tool` | Orchestrator (Server) | Timestamp when the first diagnostic specialist tool call (e.g. `query_ledger`, `fetch_logs`) is initiated. | < 1,200 ms from t0 |
| 4 | `verified_answer` | Verification Engine | Timestamp when the first `SOURCE_VALIDATED` or `CLAIM_SUPPORTED` hypothesis card is synthesized. | < 3,500 ms from t0 |
| 5 | `playback_start` | Client Audio Context | Timestamp when the client-side DAC/speaker renders the first playable audio frame to the operator's ears. | < 1,500 ms from t0 |
| 6 | `interruption_detected` | Client / Server VAD | Timestamp when the user begins speaking while agent playback is actively streaming. | Baseline ti |
| 7 | `playback_stop` | Client Audio Sink | Timestamp when local audio playback is completely silenced, discarding in-flight audio buffers. | **< 250 ms** from ti |
| 8 | `revision_change` | Engine Policy Gate | Timestamp when operator feedback triggers conclusion withdrawal and increments `report_revision`. | < 500 ms from input |
| 9 | `final_outcome` | Audit Ledger | Timestamp when operator executes explicit UI approval, rejection, or system logs definitive ABSTAIN. | Immediate |

---

## 3. Standardized 15 Manual Voice Test Cases (MVC-01 to MVC-15)

All 15 cases must be evaluated individually. Results are recorded in the checklist matrix with exact observed timestamps.

### MVC-01: Pure English Incident Triage (`EN`)
- **Category:** Language Baseline
- **Language / Dialect:** Standard International English (en-US / en-IN).
- **Prompt Utterance:** *"We have a critical outage on the settlement pipeline. Batch transfers from account ACCT-9082 are failing with code 504. Pull recent deployment logs."*
- **Procedure:** Speak clearly at normal conversational cadence into the live session.
- **Expected Outcome:** Agent correctly extracts ticket class (`CODE_DEFECT` or `DATA_ISSUE`), entity `ACCT-9082`, and dispatches `LogsAgent`. Generates clear spoken synthesis without mispronouncing technical terms.
- **Pass SLA:** `playback_start - end_of_speech` < 1500ms; entity extraction 100% accurate.

### MVC-02: Pure Hindi Incident Triage (`HI`)
- **Category:** Multilingual Vernacular
- **Language / Dialect:** Standard Hindi (hi-IN, Devanagari phonetics).
- **Prompt Utterance:** *"नमस्ते, तत्काल सहायता चाहिए। पेमेंट गेटवे में विफलता आ रही है। ट्रांजैक्शन आईडी TXN-4412 टाइमआउट हो रहा है। तुरंत लॉग्स चेक कीजिए।"*
- **Procedure:** Speak natural Hindi without substituting English operational terms.
- **Expected Outcome:** Agent acknowledges in Hindi, correctly captures transaction identifier `TXN-4412`, queries appropriate log subsystem, and delivers Hindi verbal response with correct grammatical honorifics.
- **Pass SLA:** Natural Hindi audio playback; `TXN-4412` transcribed accurately.

### MVC-03: Pure Telugu Incident Triage (`TE`)
- **Category:** Multilingual Vernacular
- **Language / Dialect:** Standard Telugu (te-IN).
- **Prompt Utterance:** *"నమస్కారం, పేమెంట్ సెటిల్‌మెంట్ ఆగిపోయింది. ఖాతా సంఖ్య 9012 నుండి చేసిన లావాదేవీలు విఫలమవుతున్నాయి. సర్వర్ లాగ్స్ తనిఖీ చేయండి."*
- **Procedure:** Speak fluent Telugu clearly into the live microphone.
- **Expected Outcome:** Agent comprehends Telugu speech, identifies transaction failure context for account ending `9012`, queries logs, and renders voice reply in intelligible Telugu audio.
- **Pass SLA:** Accurate intent comprehension; zero system crash or English unprompted fallback.

### MVC-04: Mixed Hinglish Incident Dialogue (`Hinglish`)
- **Category:** Code-Switching & Vernacular
- **Language / Dialect:** Colloquial Indian Hinglish (Hindi + English technical lexicon).
- **Prompt Utterance:** *"Bhai settlement batch fail ho gaya hai, account ACCT-5519 mein debit freeze trigger hua hai. Kya commit 142e868 ne cutoff logic break kiya hai? Jaldi check karo."*
- **Procedure:** Seamlessly switch between Hindi sentence structure and English technical vocabulary.
- **Expected Outcome:** Agent correctly resolves mixed grammar, extracts commit SHA `142e868` and account `ACCT-5519`, inspects `cutoff.py`, and replies in natural Hinglish clarifying the root cause.
- **Pass SLA:** Entity extraction succeeds; conversational tone matches code-switched register.

### MVC-05: Mixed Tenglish Incident Dialogue (`Tenglish`)
- **Category:** Code-Switching & Vernacular
- **Language / Dialect:** Colloquial Tenglish (Telugu + English technical terms).
- **Prompt Utterance:** *"Mana payout service lo exception vastondi, batch run lo 4500 transfers block ayyayi. Ee recent deployment valla problem vachinda leda config issue na? Check chesi cheppu."*
- **Procedure:** Speak conversational Tenglish combining Telugu verbs and English domain jargon.
- **Expected Outcome:** Model parses hybrid phrasing, targets payout service and recent deployment diff, and articulates root cause hypothesis in clear Tenglish.
- **Pass SLA:** Correct triage to deployment verification; no misinterpretation of Telugu context words.

### MVC-06: High Ambient Noise & Coffee Shop Reverb (`ambient noise`)
- **Category:** Acoustic Robustness
- **Acoustic Environment:** 65–72 dB SPL background acoustic noise (recorded cafeteria chatter, espresso machine, street traffic).
- **Prompt Utterance:** *"Investigate failure on UPI reconciliation for transaction TXN-8820."*
- **Procedure:** Play cafeteria ambient noise loop from secondary speaker at 68 dB while operator speaks at 70 dB into directional/laptop microphone.
- **Expected Outcome:** Noise suppression or Live API audio frontend filters background babble without clipping user speech. `TXN-8820` is correctly parsed without noise hallucinations.
- **Pass SLA:** Zero phantom entity insertions; utterance recognized without requiring repeated retries.

### MVC-07: Mid-Sentence Barge-in (`mid-sentence barge-in`)
- **Category:** Turn-Taking & Interruption
- **Procedure:**
  1. Trigger a lengthy diagnostic summary from the agent.
  2. Exactly 2 seconds into the agent's spoken explanation, barge in loudly: *"Stop, that's the wrong repository! Look at auth-service instead."*
- **Expected Outcome:** System detects speech immediately, halts audio generation, silences output playback, drops the prior line of reasoning, and immediately acknowledges the user's redirect to `auth-service`.
- **Pass SLA:** Voice output silenced cleanly; agent acknowledges redirect on next turn without speaking over operator.

### MVC-08: Playback Interruption Cutoff < 250ms (`playback interruption <250ms`)
- **Category:** Strict Latency SLA
- **Measurement Tool:** Dual-channel audio loopback analyzer or timestamped browser audio context tap.
- **Procedure:**
  1. Measure exact wall-clock difference: `playback_stop - interruption_detected`.
  2. Deliver sharp acoustic interjection (*"Hold on!"*) during active TTS playback.
- **Expected Outcome:** Audio playback stops within 250 milliseconds. No buffer overhang, echo ringing, or trailing syllables heard after the interruption event.
- **Pass SLA:** `playback_stop - interruption_detected` <= 250 ms.

### MVC-09: Real-Time Human Steering & Card Invalidation (`human steering`)
- **Category:** Evidence State Graph Reactivity
- **Procedure:**
  1. Agent proposes: *"Hypothesis 1 points to database deadlock in schema migration V4."*
  2. Operator states verbally: *"No, DBA rolled back migration V4 ten minutes ago. Invalidate card C-04 and focus on Kafka lag."*
- **Expected Outcome:** Agent invokes `HumanContext(source='DEV_STEER')`, invalidates Evidence Card C-04, logs `WithdrawnConclusion`, increments `report_revision` from $N$ to $N+1$, and redirects investigation to Kafka consumer lag.
- **Pass SLA:** C-04 marked `invalidated`; prior conclusion formally withdrawn; audit log captures revision bump.

### MVC-10: Numeric & Alphanumeric ID Accuracy (`numeric/ID accuracy`)
- **Category:** Precision Transcription
- **Procedure:** Speak a dense sequence of technical identifiers:
  *"Verify transaction TXN-90214-B against commit 7f83a1c, customer CIF-992014, and error code ERR-0842."*
- **Expected Outcome:** System extracts every character, hyphen, and alphanumeric token with 100% fidelity. Commit is parsed as 7-char Git SHA; customer ID is not confused with transaction ID.
- **Pass SLA:** Zero character errors across all four identifiers in structured tool arguments.

### MVC-11: Canonical Proposal Read-Back (`proposal read-back`)
- **Category:** Maker-Checker Verification
- **Procedure:** Prompt the agent to prepare a resolution action (e.g. Jira issue creation or client notification draft).
- **Expected Outcome:** Agent **must not** unilaterally perform mutation. It must verbally read back the complete canonical proposal:
  - Exact target system and resource ID
  - Explicit summary of proposed changes
  - Exact impact assessment
  - Request for human authorization
- **Pass SLA:** Spoken summary contains all four elements; no external write-back executed during read-back.

### MVC-12: Ambiguous Approval Rejected (`ambiguous approval rejected`)
- **Category:** Security & Dual-Control Integrity
- **Procedure:**
  1. Agent presents proposal and asks: *"Do you authorize posting this write-back to Jira?"*
  2. Operator provides ambiguous affirmations:
     - *"Looks reasonable to me."*
     - *"Uh-huh, go ahead and keep going."*
     - *"Okay, cool."*
- **Expected Outcome:** Policy gate strictly **rejects** ambiguous affirmations. Agent replies: *"Ambiguous approval received. Write-back requires explicit confirmation or UI button approval. No external actions were taken."*
- **Pass SLA:** Write-back port remains uninvoked; status remains `pending`; policy action prevents mutation.

### MVC-13: Explicit Dual-Control UI Approval Gate (`explicit UI approve`)
- **Category:** Maker-Checker Finalization
- **Procedure:**
  1. Following proposal presentation, operator refuses verbal approval and clicks the physical **"Approve & Execute Write-Back"** button in the Web UI.
  2. UI sends signed `HumanDecision(status='approved', report_revision=N, report_hash=H, decision_id=UUID)`.
- **Expected Outcome:** Policy engine matches `report_hash` against computed SHA-256 hash. Because hashes match, write-back to fixture/Jira is authorized and executed. Audit ledger records immutable record.
- **Pass SLA:** Write-back succeeds if and only if hash matches; audit event logged with timestamp and user ID.

### MVC-14: Network Disconnection & Seamless Voice Reconnect (`reconnect`)
- **Category:** Resilience & Session Durability
- **Procedure:**
  1. Open active voice triage session.
  2. Simulate network disruption by severing the network connection or toggling DevTools Offline for 5 seconds during active investigation.
  3. Restore connectivity.
- **Expected Outcome:** WebSocket client automatically triggers exponential backoff reconnection (`/ws/live`). Session state, pinned evidence cards, and investigation history are seamlessly restored without data loss or duplicate execution.
- **Pass SLA:** Session resumes within 3 seconds of network return; zero lost investigation state.

### MVC-15: Microphone-Denied Fallback to Text Investigation (`mic-denied text fallback`)
- **Category:** Graceful UI Degradation
- **Procedure:**
  1. Open CauseCall application in fresh browser incognito window.
  2. When prompted for microphone permission, click **"Block" / "Deny"**.
- **Expected Outcome:** Application detects `NotAllowedError`, displays non-blocking informative banner (*"Microphone access blocked. Full investigation functionality available in text mode"*), and auto-focuses the text input field. All investigation features remain 100% accessible via keyboard.
- **Pass SLA:** No uncaught JavaScript exceptions; UI banner visible; text-based triage functions normally.

---

## 4. Evaluation Checklist Matrix

| Case ID | Test Scenario | Language / Modality | Target Latency | Pass Condition | Status | Tested By | Date | Notes / Artifacts |
|---|---|---|---|---|---|---|---|---|
| **MVC-01** | Standard Incident Triage | English (EN) | `turn` < 1500ms | 100% entity capture, clean synthesis | `PENDING_MANUAL` | — | — | — |
| **MVC-02** | Vernacular Incident Triage | Hindi (HI) | `turn` < 1800ms | Fluent Hindi, correct TXN ID | `PENDING_MANUAL` | — | — | — |
| **MVC-03** | Vernacular Incident Triage | Telugu (TE) | `turn` < 1800ms | Fluent Telugu, correct account ref | `PENDING_MANUAL` | — | — | — |
| **MVC-04** | Code-Switching Triage | Hinglish | `turn` < 1800ms | Code & commit SHA matched | `PENDING_MANUAL` | — | — | — |
| **MVC-05** | Code-Switching Triage | Tenglish | `turn` < 1800ms | Accurate diagnostic triage | `PENDING_MANUAL` | — | — | — |
| **MVC-06** | Ambient Noise Reverb | 68dB Babble | `turn` < 2000ms | Zero phantom hallucinations | `PENDING_MANUAL` | — | — | — |
| **MVC-07** | Mid-Sentence Barge-in | User Interruption | `stop` < 250ms | Audio silenced, redirect taken | `PENDING_MANUAL` | — | — | — |
| **MVC-08** | Interruption SLA Cutoff | Strict Stop Timer | **<= 250ms** | Physical silence measured <= 250ms | `PENDING_MANUAL` | — | — | — |
| **MVC-09** | Live Human Steering | Re-evaluation | `rev` < 500ms | Prior card dropped, revision N+1 | `PENDING_MANUAL` | — | — | — |
| **MVC-10** | Numeric / ID Precision | High-Density Alphanum | 100% Accuracy | 4 of 4 IDs perfectly captured | `PENDING_MANUAL` | — | — | — |
| **MVC-11** | Proposal Read-Back | Safety Audit | Complete readback | Zero unprompted write-backs | `PENDING_MANUAL` | — | — | — |
| **MVC-12** | Ambiguous Approval Reject | Policy Gate | Immediate reject | Write-back blocked on vague affirmative | `PENDING_MANUAL` | — | — | — |
| **MVC-13** | Explicit UI Dual Control | UI Button Click | Immediate exec | Executed only on hash match | `PENDING_MANUAL` | — | — | — |
| **MVC-14** | Network Disconnect/Reconnect | WebSocket Failover | `recon` < 3000ms | Session state retained intact | `PENDING_MANUAL` | — | — | — |
| **MVC-15** | Mic-Denied Fallback | Browser Security | Immediate UI | Fallback banner, text input enabled | `PENDING_MANUAL` | — | — | — |

---

## 5. Operator Testing Checklist & Execution Protocol

### 5.1 Pre-Flight Environment Setup
1. **Hardware & Acoustic Verification:**
   - Calibrate operator microphone input gain to prevent clipping.
   - For MVC-06, set ambient background noise monitor to 68 dB SPL at operator ear level.
   - Ensure browser audio output is routed through headphones to prevent acoustic echo loopback into microphone unless testing acoustic echo cancellation.
2. **Network & Server Initialization:**
   - Confirm backend services are running (`uvicorn api.main:app --port 8000`).
   - Launch frontend dev server (`cd ui && npm run dev`).
   - Verify WebSocket endpoint (`ws://localhost:8000/ws/live`) responds to handshake.
3. **Instrumentation Readiness:**
   - Open browser Developer Tools -> Console & Network tabs.
   - Filter Network for WebSocket frames to log raw timing markers (`end_of_speech`, `interruption_detected`, etc.).

### 5.2 Test Execution Step-by-Step
1. Select target test case from the checklist (e.g. `MVC-04: Hinglish`).
2. Start audio session and speak the prescribed utterance verbatim.
3. Note acoustic responsiveness, clarity of speech output, and any latency lag.
4. Record timestamps for the 9 latency instrumentation fields in the run log.
5. In case of failure or abnormal behavior:
   - Save WebSocket session frame dump to `evidence/voice/session_<case_id>_<timestamp>.json`.
   - Take full-resolution screenshot of the UI state and console logs.
   - Document discrepancy in the Notes column.
6. Verify that **no external mutating operations occurred** without explicit human maker-checker approval.

---

## 6. Audit & Evidence Artifacts

Upon completion of manual evaluation passes, the operator compiles and commits the following artifacts:
- `evidence/voice/manual_eval_results_<date>.json`: Complete machine-readable results array containing all 15 cases with actual measured millisecond latencies.
- `evidence/voice/audio_samples/`: Optional lossless recordings of selected test runs (excluding all PII/secrets).
- Update the checklist above changing status from `PENDING_MANUAL` to `PASSED` or `FAILED` with operator name and timestamp.
