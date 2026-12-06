#!/usr/bin/env python3
"""Reusable HTTP/SSE/MCP/A2A end-to-end smoke harness for CauseCall."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

import httpx

REPO_ROOT = Path(__file__).resolve().parents[1]

SENSITIVE_KEYS_RX = re.compile(
    r"(?:secret|token|password|access_code|authorization|cookie|csrf_token|api_key)",
    re.IGNORECASE,
)
SENSITIVE_STR_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"AIza[0-9A-Za-z_-]{20,}"), "[REDACTED_GOOGLE_KEY]"),
    (re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,}"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"sk-[0-9A-Za-z_-]{20,}"), "[REDACTED_SECRET_KEY]"),
    (re.compile(r"Bearer\s+[A-Za-z0-9._-]{16,}"), "Bearer [REDACTED]"),
    (re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"), "[REDACTED_EMAIL]"),
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def redact_value(value: Any) -> Any:
    """Recursively redact secrets, tokens, cookies, and emails from evidence output."""
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for k, v in value.items():
            if SENSITIVE_KEYS_RX.search(str(k)):
                cleaned[k] = "[REDACTED]" if v else v
            else:
                cleaned[k] = redact_value(v)
        return cleaned
    if isinstance(value, list):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        text = value
        for rx, repl in SENSITIVE_STR_PATTERNS:
            text = rx.sub(repl, text)
        return text
    return value


def _parse_sse_block(lines: list[str]) -> dict[str, Any] | None:
    event_name = "message"
    event_id = None
    data_lines: list[str] = []
    for raw in lines:
        if raw.startswith(":"):
            continue
        if raw.startswith("event:"):
            event_name = raw[6:].strip()
        elif raw.startswith("id:"):
            event_id = raw[3:].strip()
        elif raw.startswith("data:"):
            data_lines.append(raw[5:].lstrip())
    if not data_lines:
        return None
    raw_data = "\n".join(data_lines)
    parsed: Any = raw_data
    try:
        parsed = json.loads(raw_data)
    except Exception:
        pass
    return {"event": event_name, "id": event_id, "data": parsed}


def _collect_sse_events(
    *,
    base_url: str,
    incident_id: str,
    cookies: httpx.Cookies,
    stop_event: threading.Event,
    collected: list[dict[str, Any]],
    last_event_id: str | None = None,
    follow: bool = False,
    max_seconds: float = 10.0,
) -> None:
    headers = {"Accept": "text/event-stream"}
    if last_event_id is not None:
        headers["Last-Event-ID"] = last_event_id
    deadline = time.monotonic() + max_seconds
    url = f"/api/incidents/{incident_id}/events" + ("?follow=true" if follow else "")
    try:
        with httpx.Client(base_url=base_url, cookies=cookies, timeout=httpx.Timeout(max_seconds, read=2.0)) as client:
            with client.stream("GET", url, headers=headers) as resp:
                if resp.status_code != 200:
                    collected.append({"event": "_http_error", "status_code": resp.status_code})
                    return
                block: list[str] = []
                for line in resp.iter_lines():
                    if time.monotonic() > deadline or stop_event.is_set():
                        break
                    if line == "":
                        parsed = _parse_sse_block(block)
                        block = []
                        if parsed is not None:
                            collected.append(parsed)
                            ev_type = (
                                parsed["data"].get("type")
                                if isinstance(parsed.get("data"), dict)
                                else parsed.get("event")
                            )
                            if ev_type in {"report_ready", "proposal_ready", "turn_cancelled", "error"}:
                                break
                    else:
                        block.append(line)
                if block:
                    parsed = _parse_sse_block(block)
                    if parsed is not None:
                        collected.append(parsed)
    except httpx.ReadTimeout:
        pass
    except Exception as exc:
        collected.append({"event": "_stream_exception", "error": type(exc).__name__})


def _extract_mcp_json(resp: httpx.Response) -> dict[str, Any]:
    ctype = resp.headers.get("content-type", "").lower()
    if "text/event-stream" in ctype:
        block: list[str] = []
        for line in resp.text.splitlines():
            if line == "":
                parsed = _parse_sse_block(block)
                block = []
                if parsed and isinstance(parsed.get("data"), dict):
                    return parsed["data"]
            else:
                block.append(line)
        if block:
            parsed = _parse_sse_block(block)
            if parsed and isinstance(parsed.get("data"), dict):
                return parsed["data"]
        return {}
    return resp.json()


def _mcp_protocol_version() -> str:
    try:
        from mcp_types.version import LATEST_PROTOCOL_VERSION  # type: ignore[import]

        return str(LATEST_PROTOCOL_VERSION)
    except Exception:
        return "2025-03-26"


def _relax_loopback_cookies(client: httpx.Client, base_url: str) -> None:
    """Allow Secure cookies returned via HTTPS Cloud Run proxy to traverse loopback HTTP."""
    if base_url.startswith(("http://127.0.0.1", "http://localhost")):
        for cookie in client.cookies.jar:
            cookie.secure = False


def run_smoke(
    *,
    base_url: str,
    access_code: str | None = None,
    action_kind: str = "stage_fixed_artifact",
    timeout: float = 20.0,
) -> dict[str, Any]:
    """Execute the end-to-end smoke suite against a running CauseCall instance."""
    base_url = base_url.rstrip("/")
    run_id = uuid.uuid4().hex[:8]
    steps: list[dict[str, Any]] = []
    evidence: dict[str, Any] = {}

    def record(name: str, ok: bool, start: float, details: dict[str, Any] | None = None) -> bool:
        steps.append(
            {
                "step": name,
                "status": "PASS" if ok else "FAIL",
                "duration_ms": int((time.perf_counter() - start) * 1000),
                "details": redact_value(details or {}),
            }
        )
        return ok

    with httpx.Client(base_url=base_url, timeout=timeout, follow_redirects=True) as client:
        # 1. /healthz (note: Google Cloud Run GFE reserves /healthz on *.run.app)
        t0 = time.perf_counter()
        try:
            r = client.get("/healthz")
            if r.status_code == 200 and r.headers.get("content-type", "").startswith("application/json"):
                body = r.json()
                ok = body.get("status") == "ok"
                record("healthz", ok, t0, {"http_status": r.status_code, "body": body})
            elif r.status_code == 404 and "google" in r.text.lower():
                r_alt = client.get("/readyz")
                alt_body = r_alt.json() if r_alt.headers.get("content-type", "").startswith("application/json") else {}
                ok = r_alt.status_code == 200 and alt_body.get("status") == "ok"
                record("healthz", ok, t0, {"http_status": r.status_code, "gfe_reserved_fallback": "/readyz", "readyz_status": r_alt.status_code})
            else:
                record("healthz", False, t0, {"http_status": r.status_code, "text": r.text[:160]})
        except Exception as exc:
            record("healthz", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        # 2. /readyz
        t0 = time.perf_counter()
        try:
            r = client.get("/readyz")
            body = r.json()
            ok = r.status_code in (200, 503) and "status" in body
            record("readyz", ok, t0, {"http_status": r.status_code, "body": body})
            evidence["readiness"] = redact_value(body)
        except Exception as exc:
            record("readyz", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        # 3. A2A AgentCard (/.well-known/agent.json)
        t0 = time.perf_counter()
        try:
            r = client.get("/.well-known/agent.json")
            card = r.json()
            ok = (
                r.status_code == 200
                and bool(card.get("name"))
                and isinstance(card.get("skills"), list)
                and len(card["skills"]) > 0
            )
            record(
                "a2a_agent_card",
                ok,
                t0,
                {
                    "http_status": r.status_code,
                    "name": card.get("name"),
                    "protocolVersion": card.get("protocolVersion"),
                    "skills_count": len(card.get("skills") or []),
                },
            )
        except Exception as exc:
            record("a2a_agent_card", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        # 4. Unauthenticated check on mutating sandbox endpoint
        t0 = time.perf_counter()
        try:
            with httpx.Client(base_url=base_url, timeout=timeout) as anon:
                unauth_r = anon.post(
                    "/api/sandbox/transactions",
                    json={
                        "amount_minor": 4500000,
                        "transfer_type": "same_day",
                        "clock_case": "early_morning_ist",
                    },
                )
            ok = unauth_r.status_code in (401, 403)
            record("unauthenticated_write_blocked", ok, t0, {"http_status": unauth_r.status_code})
        except Exception as exc:
            record("unauthenticated_write_blocked", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        # 5. POST /api/demo/session
        t0 = time.perf_counter()
        csrf_token = ""
        session_info: dict[str, Any] = {}
        try:
            r = client.post(
                "/api/demo/session",
                json={
                    "access_code": access_code,
                    "reviewer_label": f"smoke-{run_id}",
                    "mode": "reviewer" if access_code else "visitor",
                },
            )
            _relax_loopback_cookies(client, base_url)
            session_info = r.json() if r.headers.get("content-type", "").startswith("application/json") else {}
            csrf_token = str(session_info.get("csrf_token") or "")
            ok = r.status_code in (200, 201) and bool(session_info.get("session_id")) and bool(session_info.get("tenant_id"))
            record(
                "demo_session",
                ok,
                t0,
                {
                    "http_status": r.status_code,
                    "role": session_info.get("role"),
                    "scopes": session_info.get("scopes"),
                    "session_id": session_info.get("session_id"),
                },
            )
        except Exception as exc:
            record("demo_session", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        mut_headers = {"X-CSRF-Token": csrf_token} if csrf_token else {}

        # 5b. GET /api/sandbox/artifacts
        t0 = time.perf_counter()
        try:
            r_art = client.get("/api/sandbox/artifacts")
            art_body = r_art.json() if r_art.content else {}
            ok = r_art.status_code == 200 and isinstance(art_body.get("artifacts"), list) and len(art_body.get("artifacts", [])) >= 2
            record(
                "sandbox_artifacts",
                ok,
                t0,
                {
                    "http_status": r_art.status_code,
                    "artifacts_count": len(art_body.get("artifacts", [])) if isinstance(art_body.get("artifacts"), list) else 0,
                },
            )
        except Exception as exc:
            record("sandbox_artifacts", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        # 6. POST /api/sandbox/transactions (early_morning_ist failing)
        t0 = time.perf_counter()
        incident_id = ""
        tx_res: dict[str, Any] = {}
        try:
            r = client.post(
                "/api/sandbox/transactions",
                headers=mut_headers,
                json={
                    "amount_minor": 4500000,
                    "transfer_type": "same_day",
                    "tier": "standard",
                    "clock_case": "early_morning_ist",
                    "idempotency_key": f"smoke-tx-{run_id}",
                },
            )
            tx_res = r.json() if r.content else {}
            incident_id = str(tx_res.get("incident_id") or "")
            ok = (
                r.status_code == 200
                and tx_res.get("ok") is False
                and bool(tx_res.get("trace_id"))
                and bool(tx_res.get("runtime_sha"))
                and bool(incident_id)
            )
            record(
                "sandbox_transaction_early_morning_ist",
                ok,
                t0,
                {
                    "http_status": r.status_code,
                    "sandbox_http_status": tx_res.get("http_status"),
                    "tx_ok": tx_res.get("ok"),
                    "transfer_id": tx_res.get("transfer_id"),
                    "trace_id": tx_res.get("trace_id"),
                    "artifact_id": tx_res.get("artifact_id"),
                    "runtime_sha": tx_res.get("runtime_sha"),
                    "error_code": tx_res.get("error_code"),
                    "incident_id": incident_id,
                },
            )
        except Exception as exc:
            record("sandbox_transaction_early_morning_ist", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

        # 7. Verify incident listing & detail
        t0 = time.perf_counter()
        incident: dict[str, Any] = {}
        incident_revision = 1
        if incident_id:
            try:
                r_list = client.get("/api/incidents")
                r_get = client.get(f"/api/incidents/{incident_id}")
                raw_inc = r_get.json() if r_get.status_code == 200 else {}
                incident = raw_inc.get("incident") if isinstance(raw_inc.get("incident"), dict) else raw_inc
                incident_revision = int(incident.get("revision", 1))
                listed_ids = [item.get("incident_id") for item in (r_list.json() if r_list.status_code == 200 else []) if isinstance(item, dict)]
                ok = r_list.status_code == 200 and r_get.status_code == 200 and incident_id in listed_ids
                record(
                    "incident_created_and_listed",
                    ok,
                    t0,
                    {"incident_id": incident_id, "revision": incident_revision, "status": incident.get("status")},
                )
            except Exception as exc:
                record("incident_created_and_listed", False, t0, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            record("incident_created_and_listed", False, t0, {"error": "No incident_id from sandbox transaction"})

        # 8. Turn execution + SSE stream + Last-Event-ID replay
        t0 = time.perf_counter()
        if incident_id:
            sse_events: list[dict[str, Any]] = []
            stop_sse = threading.Event()
            sse_thread = threading.Thread(
                target=_collect_sse_events,
                kwargs={
                    "base_url": base_url,
                    "incident_id": incident_id,
                    "cookies": client.cookies,
                    "stop_event": stop_sse,
                    "collected": sse_events,
                    "follow": True,
                    "max_seconds": min(timeout, 15.0),
                },
                daemon=True,
            )
            sse_thread.start()
            time.sleep(0.15)
            try:
                r_turn = client.post(
                    f"/api/incidents/{incident_id}/turns",
                    headers=mut_headers,
                    json={
                        "message": "Investigate why this early morning IST transfer failed. Cite trace, logs, and exact commit SHA.",
                        "expected_revision": incident_revision,
                        "client_request_id": f"smoke-turn-{run_id}",
                        "modality": "text",
                    },
                )
                turn_body = r_turn.json() if r_turn.content else {}
                sse_thread.join(timeout=5.0)
                stop_sse.set()

                replay_events: list[dict[str, Any]] = []
                stop_replay = threading.Event()
                _collect_sse_events(
                    base_url=base_url,
                    incident_id=incident_id,
                    cookies=client.cookies,
                    stop_event=stop_replay,
                    collected=replay_events,
                    last_event_id="0",
                    max_seconds=2.5,
                )

                r_get = client.get(f"/api/incidents/{incident_id}")
                if r_get.status_code == 200:
                    raw_inc = r_get.json()
                    incident = raw_inc.get("incident") if isinstance(raw_inc.get("incident"), dict) else raw_inc
                    incident_revision = int(incident.get("revision", incident_revision))

                all_events = sse_events or replay_events
                event_types = [
                    ev["data"].get("type") if isinstance(ev.get("data"), dict) else ev.get("event")
                    for ev in all_events
                ]
                ok = r_turn.status_code in (200, 202) and bool(turn_body.get("turn_id")) and len(all_events) > 0
                record(
                    "turn_and_sse_stream",
                    ok,
                    t0,
                    {
                        "turn_http_status": r_turn.status_code,
                        "turn_id": turn_body.get("turn_id"),
                        "new_revision": incident_revision,
                        "sse_live_count": len(sse_events),
                        "sse_replay_count": len(replay_events),
                        "event_types": event_types[:20],
                    },
                )
            except Exception as exc:
                stop_sse.set()
                record("turn_and_sse_stream", False, t0, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            record("turn_and_sse_stream", False, t0, {"error": "Skipped due to missing incident_id"})

        # 9. Proposal creation -> Edit invalidation -> Rejection -> Approval -> Operation receipts
        p1: dict[str, Any] = {}
        p2: dict[str, Any] = {}
        p3: dict[str, Any] = {}

        def _create_proposal(severity: str, assignee: str, title_suffix: str) -> httpx.Response:
            return client.post(
                f"/api/incidents/{incident_id}/proposals",
                headers=mut_headers,
                json={
                    "action_kind": action_kind,
                    "severity": severity,
                    "assignee": assignee,
                    "owner_team": "team-payments",
                    "title": f"Remediate IST cutoff failure ({title_suffix})",
                    "description": "Stage fixed artifact and verify same-input regression on transfers-demo-app.",
                    "target_repo": os.getenv("GITHUB_REPO", "mahesh-mettireddy/causecall"),
                    "target_jira_project": os.getenv("JIRA_PROJECT", "CC"),
                    "fixed_artifact_id": "fixed",
                    "expected_incident_revision": incident_revision,
                },
            )

        # 9a. Create P1
        t0 = time.perf_counter()
        if incident_id:
            try:
                r_p1 = _create_proposal("P2", "oncall-payments", "p1")
                p1 = r_p1.json() if r_p1.content else {}
                ok = r_p1.status_code in (200, 201) and bool(p1.get("proposal_id")) and bool(p1.get("canonical_hash"))
                record(
                    "proposal_create",
                    ok,
                    t0,
                    {
                        "http_status": r_p1.status_code,
                        "proposal_id": p1.get("proposal_id"),
                        "action_revision": p1.get("action_revision"),
                        "status": p1.get("status"),
                    },
                )
            except Exception as exc:
                record("proposal_create", False, t0, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            record("proposal_create", False, t0, {"error": "Skipped due to missing incident_id"})

        # 9b. Edit P1 -> creates P2 and invalidates P1
        t0 = time.perf_counter()
        if p1.get("proposal_id"):
            try:
                r_edit = client.post(
                    f"/api/proposals/{p1['proposal_id']}/decision",
                    headers=mut_headers,
                    json={
                        "decision": "edit",
                        "challenge_id": p1["challenge_id"],
                        "expected_incident_revision": p1["incident_revision"],
                        "expected_action_revision": p1["action_revision"],
                        "expected_hash": p1["canonical_hash"],
                        "client_request_id": f"smoke-edit-{run_id}",
                        "edits": {"severity": "P1", "assignee": "lead-payments"},
                        "reason": "Escalate priority during smoke edit check",
                    },
                )
                edit_body = r_edit.json() if r_edit.content else {}
                p2 = edit_body.get("proposal") or edit_body.get("new_proposal") or edit_body
                if isinstance(p2, dict) and p2.get("proposal_id") == p1["proposal_id"] and isinstance(edit_body.get("replacement"), dict):
                    p2 = edit_body["replacement"]

                stale_r = client.post(
                    f"/api/proposals/{p1['proposal_id']}/decision",
                    headers=mut_headers,
                    json={
                        "decision": "approve",
                        "challenge_id": p1["challenge_id"],
                        "expected_incident_revision": p1["incident_revision"],
                        "expected_action_revision": p1["action_revision"],
                        "expected_hash": p1["canonical_hash"],
                        "client_request_id": f"smoke-stale-approve-{run_id}",
                        "confirmation_phrase": "approve remediation",
                    },
                )
                ok = (
                    r_edit.status_code == 200
                    and isinstance(p2, dict)
                    and bool(p2.get("proposal_id"))
                    and p2.get("canonical_hash") != p1.get("canonical_hash")
                    and stale_r.status_code in (400, 403, 409, 410, 422)
                )
                record(
                    "proposal_edit_invalidation",
                    ok,
                    t0,
                    {
                        "edit_http_status": r_edit.status_code,
                        "new_proposal_id": p2.get("proposal_id") if isinstance(p2, dict) else None,
                        "new_action_revision": p2.get("action_revision") if isinstance(p2, dict) else None,
                        "stale_approve_status": stale_r.status_code,
                    },
                )
            except Exception as exc:
                record("proposal_edit_invalidation", False, t0, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            record("proposal_edit_invalidation", False, t0, {"error": "Skipped due to missing proposal P1"})

        # 9c. Reject P2
        t0 = time.perf_counter()
        if isinstance(p2, dict) and p2.get("proposal_id"):
            try:
                r_rej = client.post(
                    f"/api/proposals/{p2['proposal_id']}/decision",
                    headers=mut_headers,
                    json={
                        "decision": "reject",
                        "challenge_id": p2["challenge_id"],
                        "expected_incident_revision": p2["incident_revision"],
                        "expected_action_revision": p2["action_revision"],
                        "expected_hash": p2["canonical_hash"],
                        "client_request_id": f"smoke-reject-{run_id}",
                        "reason": "Smoke reject path check",
                    },
                )
                rej_body = r_rej.json() if r_rej.content else {}
                rej_prop = rej_body.get("proposal") or rej_body
                ok = r_rej.status_code == 200 and rej_prop.get("status") == "rejected" and not rej_body.get("operation")
                record(
                    "proposal_reject",
                    ok,
                    t0,
                    {"http_status": r_rej.status_code, "proposal_status": rej_prop.get("status")},
                )
            except Exception as exc:
                record("proposal_reject", False, t0, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            record("proposal_reject", False, t0, {"error": "Skipped due to missing proposal P2"})

        # 9d. Create P3 -> Approve -> Verify operation status/receipts
        t0 = time.perf_counter()
        if incident_id:
            try:
                r_inc = client.get(f"/api/incidents/{incident_id}")
                if r_inc.status_code == 200:
                    raw_inc = r_inc.json()
                    inc_obj = raw_inc.get("incident") if isinstance(raw_inc.get("incident"), dict) else raw_inc
                    incident_revision = int(inc_obj.get("revision", incident_revision))
                r_p3 = _create_proposal("P1", "lead-payments", "p3-approve")
                p3 = r_p3.json() if r_p3.content else {}
                r_app = client.post(
                    f"/api/proposals/{p3['proposal_id']}/decision",
                    headers=mut_headers,
                    json={
                        "decision": "approve",
                        "challenge_id": p3["challenge_id"],
                        "expected_incident_revision": p3["incident_revision"],
                        "expected_action_revision": p3["action_revision"],
                        "expected_hash": p3["canonical_hash"],
                        "client_request_id": f"smoke-approve-{run_id}",
                        "confirmation_phrase": "approve remediation",
                    },
                )
                app_body = r_app.json() if r_app.content else {}
                op_obj = app_body.get("operation") or app_body
                op_id = str(op_obj.get("operation_id") or "")
                r_op = client.get(f"/api/operations/{op_id}") if op_id else None
                op_detail = r_op.json() if (r_op is not None and r_op.status_code == 200) else {}

                replay_app = client.post(
                    f"/api/proposals/{p3['proposal_id']}/decision",
                    headers=mut_headers,
                    json={
                        "decision": "approve",
                        "challenge_id": p3["challenge_id"],
                        "expected_incident_revision": p3["incident_revision"],
                        "expected_action_revision": p3["action_revision"],
                        "expected_hash": p3["canonical_hash"],
                        "client_request_id": f"smoke-replay-approve-{run_id}",
                        "confirmation_phrase": "approve remediation",
                    },
                )
                no_dup = replay_app.status_code in (400, 403, 409, 410, 422)

                ok = (
                    r_p3.status_code in (200, 201)
                    and r_app.status_code == 200
                    and bool(op_id)
                    and r_op is not None
                    and r_op.status_code == 200
                    and no_dup
                )
                record(
                    "proposal_approve_and_operation_receipts",
                    ok,
                    t0,
                    {
                        "approve_http_status": r_app.status_code,
                        "operation_id": op_id,
                        "operation_status": op_detail.get("status"),
                        "effects": op_detail.get("effects"),
                        "receipts_count": len(op_detail.get("receipts") or []),
                        "replay_blocked_status": replay_app.status_code,
                    },
                )
            except Exception as exc:
                record("proposal_approve_and_operation_receipts", False, t0, {"error": f"{type(exc).__name__}: {exc}"})
        else:
            record("proposal_approve_and_operation_receipts", False, t0, {"error": "Skipped due to missing incident_id"})

        # 10. MCP Streamable HTTP initialize + tools/list
        t0 = time.perf_counter()
        try:
            mcp_headers = {
                "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json",
                **mut_headers,
            }
            proto_ver = _mcp_protocol_version()
            r_init = client.post(
                "/mcp",
                headers=mcp_headers,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": proto_ver,
                        "capabilities": {},
                        "clientInfo": {"name": "causecall-smoke-e2e", "version": "1.0.0"},
                    },
                },
            )
            init_data = _extract_mcp_json(r_init) if r_init.status_code == 200 else {}
            mcp_session_id = r_init.headers.get("mcp-session-id")
            if mcp_session_id:
                mcp_headers["Mcp-Session-Id"] = mcp_session_id
            negotiated_proto = (
                init_data.get("result", {}).get("protocolVersion")
                if isinstance(init_data.get("result"), dict)
                else None
            )
            if negotiated_proto:
                mcp_headers["MCP-Protocol-Version"] = str(negotiated_proto)

            client.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )
            r_tools = client.post(
                "/mcp",
                headers=mcp_headers,
                json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            )
            tools_data = _extract_mcp_json(r_tools) if r_tools.status_code == 200 else {}
            tools_list = (
                tools_data.get("result", {}).get("tools", [])
                if isinstance(tools_data.get("result"), dict)
                else []
            )
            with httpx.Client(base_url=base_url, timeout=timeout) as anon:
                unauth_mcp = anon.post(
                    "/mcp",
                    headers={"Accept": "application/json, text/event-stream", "Content-Type": "application/json"},
                    json={"jsonrpc": "2.0", "id": 99, "method": "tools/list", "params": {}},
                )
            ok = (
                r_init.status_code == 200
                and r_tools.status_code == 200
                and isinstance(tools_list, list)
                and len(tools_list) > 0
            )
            record(
                "mcp_initialize_and_tools_list",
                ok,
                t0,
                {
                    "init_status": r_init.status_code,
                    "tools_status": r_tools.status_code,
                    "negotiated_protocol": negotiated_proto,
                    "tool_names": [t.get("name") for t in tools_list if isinstance(t, dict)],
                    "unauth_mcp_status": unauth_mcp.status_code,
                },
            )
        except Exception as exc:
            record("mcp_initialize_and_tools_list", False, t0, {"error": f"{type(exc).__name__}: {exc}"})

    failed = [s for s in steps if s["status"] != "PASS"]
    return redact_value(
        {
            "schema_version": 1,
            "timestamp_utc": _utc_now(),
            "base_url": base_url,
            "run_id": run_id,
            "summary": {
                "total": len(steps),
                "passed": len(steps) - len(failed),
                "failed": len(failed),
                "overall": "PASS" if not failed else "FAIL",
            },
            "steps": steps,
            "evidence": evidence,
        }
    )


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CauseCall reusable E2E HTTP/SSE/MCP/A2A smoke harness.")
    parser.add_argument("--base-url", default="http://127.0.0.1:8080", help="Target CauseCall base URL.")
    parser.add_argument("--access-code", default=os.getenv("CAUSECALL_REVIEWER_ACCESS_CODE"), help="Optional reviewer access code.")
    parser.add_argument(
        "--action-kind",
        default="stage_fixed_artifact",
        choices=("stage_fixed_artifact", "create_github_issue", "create_jira_ticket", "create_remediation_pr", "composite_remediation"),
        help="ActionKind to exercise in the proposal approval flow.",
    )
    parser.add_argument("--timeout", type=float, default=20.0, help="HTTP request timeout in seconds.")
    parser.add_argument("--out", type=Path, default=REPO_ROOT / "evidence" / "smoke-e2e-report.json", help="Path to write redacted JSON report.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    report = run_smoke(
        base_url=args.base_url,
        access_code=args.access_code,
        action_kind=args.action_kind,
        timeout=args.timeout,
    )
    rendered = json.dumps(report, indent=2)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    return 0 if report["summary"]["overall"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
