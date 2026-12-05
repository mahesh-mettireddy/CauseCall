"""
api/a2a.py
----------
Hardened, strictly read-only Google Agent2Agent (A2A) Protocol adapter for CauseCall.

Exposes:
  - GET  /.well-known/agent.json : Canonical A2A AgentCard discovery document
  - GET  /api/a2a/agent-card     : Alias for UI / API inspection
  - POST /a2a/tasks/send         : Read-only A2A Task submission (REST & JSON-RPC 2.0)
  - POST /a2a/message/send       : A2A v0.3 alias (strictly read-only)
  - POST /a2a                    : Canonical A2A JSON-RPC 2.0 endpoint (`tasks/send`, `message/send`, `tasks/get`)
  - GET  /a2a/tasks/{task_id}    : Scoped read-only A2A Task retrieval

Security guarantees:
  - Strictly read-only: NEVER executes ActionService mutations, WritePort, or external write-back.
  - Scoped task isolation: callers can only retrieve tasks created within their own scope/tenant.
  - Optional enterprise Bearer gate via CAUSECALL_A2A_TOKEN (or authenticated CauseCall session).
  - All inbound text and outbound artifacts are scrubbed through PIIGuard + LeakCheck.
"""

from __future__ import annotations

import hmac
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from slowapi import Limiter
from slowapi.util import get_remote_address

from causecall.auth import authenticate_optional, validate_origin
from causecall.store import get_state_store
from engine.agents.specialists import describe_langgraph_swarm
from engine.leakcheck import check_customer_reply, sanitize_or_flag
from engine.orchestrator import get_manager
from engine.pii_guard import get_pii_guard
from engine.schemas import HumanContext, InvestigationCreateRequest, PolicyAction, ReportOutput

router = APIRouter(tags=["A2A Protocol"])

_a2a_limiter = Limiter(key_func=get_remote_address)
_A2A_TASK_MAP: Dict[str, Dict[str, str]] = {}

_FORBIDDEN_WRITE_METHODS = {
    "tasks/approve",
    "tasks/execute",
    "tasks/writeback",
    "proposals/create",
    "proposals/decide",
    "actions/execute",
}


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _resolve_a2a_scope(request: Request) -> str:
    """Validate optional A2A bearer/session auth and derive isolated caller scope."""
    validate_origin(request)
    store = getattr(request.app.state, "causecall_store", None) or get_state_store()
    session = authenticate_optional(request, store)
    if session is not None:
        return f"tenant:{session.tenant_id}"

    configured_a2a_token = os.getenv("CAUSECALL_A2A_TOKEN", "").strip()
    auth_header = request.headers.get("authorization", "")
    supplied_bearer = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""

    if configured_a2a_token:
        if not supplied_bearer or not hmac.compare_digest(supplied_bearer, configured_a2a_token):
            raise HTTPException(status_code=401, detail="Valid A2A Bearer token required")
        return "a2a:enterprise"

    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        raise HTTPException(
            status_code=401,
            detail="A2A requires authenticated session or configured CAUSECALL_A2A_TOKEN outside local mode",
        )

    return "a2a:public"


def build_agent_card(base_url: str = "") -> Dict[str, Any]:
    """Construct the canonical Google A2A AgentCard descriptor (strictly read-only)."""
    root = base_url.rstrip("/") if base_url else ""
    swarm_info = describe_langgraph_swarm()
    return {
        "name": "TriagePilot / CauseCall Autonomous Incident Analyst",
        "description": (
            "Read-only enterprise neuro-symbolic incident analyst and evidentiary bridge. "
            "Coordinates a 5-specialist LangGraph StateGraph swarm across Git repositories, "
            "structured telemetry, transaction ledgers, and SOP runbooks with "
            "deterministic Python citation verification. External writes are disabled on A2A "
            "and require first-party authenticated CauseCall human approval."
        ),
        "url": f"{root}/a2a",
        "version": "2.0.0",
        "protocolVersion": "0.2.1",
        "provider": {
            "organization": "CauseCall Enterprise",
            "url": f"{root}/",
        },
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": True,
            "readOnly": True,
            "externalWriteBackAllowed": False,
        },
        "authentication": {
            "schemes": ["Bearer"],
        },
        "defaultInputModes": ["text/plain", "application/json"],
        "defaultOutputModes": ["application/json", "text/markdown"],
        "langgraphOrchestration": swarm_info,
        "adkOrchestration": swarm_info,
        "adk_orchestration": swarm_info,
        "skills": [
            {
                "id": "incident_root_cause_triage",
                "name": "Read-Only 4-Way Root Cause Triage",
                "description": (
                    "Ingests incident reports, scrubs PII deterministically, and dispatches "
                    "a selective LangGraph specialist swarm across Logs, Git AST, Records, Runbooks, and History."
                ),
                "tags": ["incident-response", "sre", "root-cause-analysis", "read-only"],
                "examples": [
                    "Investigate rejected same-day transfer after 4:00 PM IST.",
                    "Triage live fee calculation discrepancy on recent commit in transfers-demo-app.",
                ],
            },
            {
                "id": "deterministic_evidence_verification",
                "name": "Deterministic Citation & Contradiction Verification",
                "description": (
                    "Pure-Python verification of every proposed EvidenceCard against "
                    "pinned 40-character Git SHAs, UTC log timestamps, and 4-way contradiction detection."
                ),
                "tags": ["verification", "zero-hallucination", "neuro-symbolic", "read-only"],
                "examples": [
                    "Verify whether commit SHA and line numbers match live repository state.",
                ],
            },
            {
                "id": "read_only_remediation_drafting",
                "name": "Read-Only Customer & Engineering Draft Synthesis",
                "description": (
                    "Generates LeakCheck-sanitized read-only summaries and draft recommendations "
                    "without executing any GitHub, Jira, or sandbox write-back."
                ),
                "tags": ["read-only", "leak-check", "drafting"],
                "examples": [
                    "Draft customer-safe explanation and engineering issue recommendation (read-only).",
                ],
            },
        ],
    }


def _report_to_a2a_task(task_id: str, report: ReportOutput) -> Dict[str, Any]:
    """Convert a ReportOutput into a strictly read-only, PII/leak-checked A2A Task."""
    guard = get_pii_guard()
    if report.trust.policy_action == PolicyAction.ABSTAIN:
        a2a_state = "input-required"
    elif report.trust.policy_action == PolicyAction.ESCALATE_SECURITY:
        a2a_state = "failed"
    else:
        a2a_state = "completed"

    safe_summary = guard.scrub(report.summary, max_chars=2000).scrubbed_text
    safe_reply = guard.scrub(report.customer_reply_draft, max_chars=2000).scrubbed_text
    if not check_customer_reply(safe_reply).passed:
        safe_reply, _ = sanitize_or_flag(safe_reply)

    artifacts: List[Dict[str, Any]] = [
        {
            "name": "verified_triage_report",
            "description": "Read-only neuro-symbolic ReportOutput with verified evidence cards and trust math",
            "parts": [
                {
                    "type": "text",
                    "text": safe_summary,
                },
                {
                    "type": "data",
                    "data": {
                        "investigation_id": report.investigation_id,
                        "ticket_class": report.ticket_class.value,
                        "severity": report.severity.value,
                        "trust_score": report.trust.score,
                        "trust_band": report.trust.band.value,
                        "policy_action": report.trust.policy_action.value,
                        "verified_claims_count": report.verified_claims_count,
                        "dropped_claims_count": report.dropped_claims_count,
                        "culprit_files": (
                            report.probable_root_cause.culprit_files
                            if report.probable_root_cause
                            else []
                        ),
                        "culprit_commit": (
                            report.probable_root_cause.culprit_commit
                            if report.probable_root_cause
                            else None
                        ),
                        "report_hash": report.report_hash,
                        "read_only": True,
                        "write_back_executed": False,
                    },
                },
            ],
        },
        {
            "name": "customer_safe_reply",
            "description": "LeakCheck-sanitized read-only customer response draft",
            "parts": [
                {
                    "type": "text",
                    "text": safe_reply,
                }
            ],
        },
    ]

    if report.jira_draft:
        draft_data = report.jira_draft.model_dump(mode="json")
        draft_data["title"] = guard.scrub(str(draft_data.get("title") or ""), max_chars=200).scrubbed_text
        draft_data["description"] = guard.scrub(str(draft_data.get("description") or ""), max_chars=1500).scrubbed_text
        draft_data["read_only_draft"] = True
        draft_data["write_back_executed"] = False
        artifacts.append(
            {
                "name": "engineering_issue_draft",
                "description": "Read-only verified engineering issue draft (not submitted externally)",
                "parts": [{"type": "data", "data": draft_data}],
            }
        )

    return {
        "id": task_id,
        "sessionId": report.investigation_id,
        "investigation_id": report.investigation_id,
        "status": {
            "state": a2a_state,
            "timestamp": _utc_now(),
            "message": {
                "role": "agent",
                "parts": [{"type": "text", "text": safe_summary}],
            },
        },
        "artifacts": artifacts,
        "metadata": {
            "protocol": "A2A/0.2.1",
            "read_only": True,
            "external_write_back_allowed": False,
            "adk_active_agents": report.routing_plan.active_agents,
            "tool_calls_used": report.metrics.get("tool_calls", 0),
            "report_hash": report.report_hash,
            "audit_ref": report.audit_ref,
        },
    }


def _extract_text_from_a2a_params(params: Dict[str, Any]) -> tuple[str, str, Optional[HumanContext]]:
    """Extract scrubbed ticket text, allowlisted scenario_id, and optional HumanContext."""
    guard = get_pii_guard()
    raw_scenario = str(
        params.get("scenario_id")
        or (params.get("metadata") or {}).get("scenario_id")
        or ((params.get("message") or {}).get("metadata") or {}).get("scenario_id")
        or "LIVE"
    ).strip()
    if raw_scenario not in {"LIVE", "CUSTOM"} and not re.fullmatch(r"S\d{2}", raw_scenario):
        raise HTTPException(status_code=400, detail=f"Invalid scenario_id '{raw_scenario}'")

    text_chunks: List[str] = []
    if isinstance(params.get("text"), str) and params["text"].strip():
        text_chunks.append(params["text"].strip())

    msg = params.get("message") or {}
    if isinstance(msg, dict):
        for part in msg.get("parts", []):
            if isinstance(part, dict):
                if part.get("type") == "text" and part.get("text"):
                    text_chunks.append(str(part["text"]).strip())
                elif part.get("type") == "data" and isinstance(part.get("data"), dict):
                    d = part["data"]
                    if d.get("text"):
                        text_chunks.append(str(d["text"]).strip())
                    if d.get("scenario_id"):
                        cand = str(d["scenario_id"]).strip()
                        if cand in {"LIVE", "CUSTOM"} or re.fullmatch(r"S\d{2}", cand):
                            raw_scenario = cand

    combined_text = guard.scrub("\n".join(text_chunks).strip(), max_chars=1450).scrubbed_text
    human_ctx = None
    if params.get("human_context") and isinstance(params["human_context"], dict):
        hc_raw = dict(params["human_context"])
        if "message" in hc_raw:
            hc_raw["message"] = guard.scrub(str(hc_raw["message"]), max_chars=950).scrubbed_text
        human_ctx = HumanContext(**hc_raw)

    return combined_text, raw_scenario, human_ctx


@router.get("/.well-known/agent.json")
@router.get("/api/a2a/agent-card")
async def get_a2a_agent_card(request: Request) -> Dict[str, Any]:
    """Return the canonical Google A2A AgentCard discovery document."""
    base = str(request.base_url).rstrip("/")
    return build_agent_card(base)


@router.post("/a2a/tasks/send")
@router.post("/a2a/message/send")
@_a2a_limiter.limit("30/minute")
async def a2a_send_task(request: Request, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Strictly read-only A2A Task/Message triage execution (no external mutations)."""
    scope_key = _resolve_a2a_scope(request)
    params = payload.get("params", payload) if isinstance(payload, dict) else {}
    if not isinstance(params, dict):
        raise HTTPException(status_code=400, detail="Invalid A2A params payload")

    # Reject explicit mutation attempts on read-only A2A surface
    if params.get("auto_approve") or params.get("execute_writeback") or params.get("decision"):
        raise HTTPException(
            status_code=403,
            detail="A2A endpoint is strictly read-only; approvals and external writes require first-party session",
        )

    task_id = str(params.get("id") or f"a2a-task-{uuid.uuid4().hex[:8]}")
    existing = _A2A_TASK_MAP.get(task_id)
    if existing and existing.get("scope") != scope_key:
        raise HTTPException(status_code=409, detail="Task ID already belongs to another caller scope")
    text, scenario_id, human_ctx = _extract_text_from_a2a_params(params)
    if not text and scenario_id in ("LIVE", "CUSTOM"):
        text = "Live transaction incident escalated via A2A protocol for read-only root-cause verification."

    manager = get_manager()
    req = InvestigationCreateRequest(
        scenario_id=scenario_id,
        text=text or None,
        mode="live",
        human_context=human_ctx,
    )
    inv_id = await manager.start_investigation(req, wait=True)
    if len(_A2A_TASK_MAP) >= 500:
        _A2A_TASK_MAP.pop(next(iter(_A2A_TASK_MAP)), None)
    _A2A_TASK_MAP[task_id] = {"investigation_id": inv_id, "scope": scope_key}
    report = await manager.wait_for_report(inv_id, timeout=10.0)
    if report is None:
        raise HTTPException(status_code=500, detail=f"A2A task {task_id} did not complete")

    task_result = _report_to_a2a_task(task_id, report)
    if "jsonrpc" in payload:
        return {
            "jsonrpc": "2.0",
            "id": payload.get("id", task_id),
            "result": task_result,
        }
    return task_result


@router.post("/a2a")
@_a2a_limiter.limit("30/minute")
async def a2a_jsonrpc_endpoint(request: Request, payload: Dict[str, Any]) -> Dict[str, Any]:
    """Canonical read-only JSON-RPC 2.0 endpoint for Google A2A protocol."""
    scope_key = _resolve_a2a_scope(request)
    method = str(payload.get("method", "tasks/send"))
    rpc_id = payload.get("id", "1")
    params = payload.get("params", {})

    if method in _FORBIDDEN_WRITE_METHODS:
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {
                "code": -32003,
                "message": "A2A endpoint is strictly read-only; external mutations are forbidden",
            },
        }

    if method in ("tasks/send", "message/send"):
        return await a2a_send_task(request, payload)
    if method == "message/stream":
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "error": {"code": -32601, "message": "Streaming SSE not enabled on JSON-RPC POST /a2a; use message/send or /api/incidents/{id}/events"},
        }

    if method in ("tasks/get", "message/get"):
        task_id = str((params or {}).get("id") or "")
        entry = _A2A_TASK_MAP.get(task_id)
        if not entry or entry.get("scope") != scope_key:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32001, "message": f"Task {task_id} not found"},
            }
        manager = get_manager()
        report = manager.get_report(entry["investigation_id"])
        if not report:
            return {
                "jsonrpc": "2.0",
                "id": rpc_id,
                "error": {"code": -32001, "message": f"Task {task_id} not found"},
            }
        return {
            "jsonrpc": "2.0",
            "id": rpc_id,
            "result": _report_to_a2a_task(task_id, report),
        }

    return {
        "jsonrpc": "2.0",
        "id": rpc_id,
        "error": {"code": -32601, "message": f"Unsupported A2A method: {method}"},
    }


@router.get("/a2a/tasks/{task_id}")
async def a2a_get_task(request: Request, task_id: str) -> Dict[str, Any]:
    """Fetch a scoped read-only A2A Task by its task ID."""
    scope_key = _resolve_a2a_scope(request)
    entry = _A2A_TASK_MAP.get(task_id)
    if not entry or entry.get("scope") != scope_key:
        raise HTTPException(status_code=404, detail=f"A2A Task {task_id} not found")
    manager = get_manager()
    report = await manager.wait_for_report(entry["investigation_id"], timeout=2.0)
    if report is None:
        raise HTTPException(status_code=404, detail=f"A2A Task {task_id} not found")
    return _report_to_a2a_task(task_id, report)
