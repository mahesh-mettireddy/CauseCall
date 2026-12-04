# Goldfish Adversarial QA Review Log

Fresh-eyes review after each slice. Every bug caught and its fix.

| # | Slice | Finding | Severity | Fix |
|---|---|---|---|---|
| 1 | Baseline | `_JsonFileStore.all()` crashed on a BOM or `[]` line in `audit_chain.json`, failing test collection (7 failures, 5 collection errors) | High | Read with `utf-8-sig`; skip blank, legacy-array and corrupt lines |
| 2 | 2.4 Voice | `passthrough_text` PII count returned 0 because the count came from a second scrub of already-scrubbed text | Medium | Count taken from the first scrub of the raw text |
| 3 | 2.4 Voice | `POST /api/voice/transcribe` had no `passthrough_text` field, so the browser-speech fallback returned empty text (also broke the `VoiceInputWidget`) | High | Added optional field and wired it through; regression test `test_voice_passthrough_route_scrubs_pii` |
| 4 | 2.5 Pi | Fallback called `generate_json` (Gemini only), so chat never reached the HF and Groq tiers | High | Fallback now calls `generate_json_with_tier_fallover` |
| 5 | 2.6 Chat | Blocking `httpx` connector calls ran on the event loop inside the SSE generator | Medium | Wrapped in `asyncio.to_thread` |
| 6 | 2.6 Chat | Live-pulled data (GitHub issue text, URL bodies) reached the LLM prompt unscrubbed | High | Serialized live data goes through `PIIGuard.scrub` |
| 7 | Eval | Benchmark script printed emoji and crashed under Windows cp1252 | Low | ASCII output; `sys.path` bootstrap |

## Known limitations (not fixed)

- SSRF validation resolves DNS before the request, then httpx resolves again. A DNS-rebinding attacker could race the two lookups. Redirects are disabled, which closes the common bypass. Pinning the resolved IP would close the rest.
- Presidio is optional and not installed by default. Without it, name and location detection is regex-only (labelled names, honorifics). Structured identifiers and secrets are covered.
- The chat verdict without any LLM key is a fixed neutral default (P3, 0.5, MEDIUM), not a content-derived verdict.
- Kokoro-82M and Whisper HTTP tiers, and the Pi RPC protocol, are untested against live services (no keys or binary here). Only the fallback paths are exercised.
- `requirements.txt` still includes `google-adk` and Firestore libraries. Measured Render Free RAM has not been verified against the 200 MB target.
