"""
api/main.py
-----------
FastAPI application for CauseCall.
Exposes REST, SSE, WebSocket voice, MCP, and A2A interfaces for incident investigation and governed remediation.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
import os
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Literal
import uuid

import yaml
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.types import Receive, Scope, Send
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from sse_starlette.sse import EventSourceResponse

import engine.audit as audit
from api.a2a import router as a2a_router
from api.causecall_routes import _EVENT_BUS, router as causecall_router
from api.voice import router as voice_router
from api.voice_live import router as voice_live_router
from api.metrics import router as metrics_router
from api.ingest import router as ingest_router
from api.connectors import router as connectors_live_router
from api.chat import router as chat_router
from api.ratelimit import limiter
from api.sse import event_generator
from causecall.action_service import ActionService, resolve_default_sandbox_client
from causecall.auth import authenticate_request
from causecall.contracts import DemoSessionInfo, ProposalDecisionRequest
from causecall.integrations.providers import GitHubProvider, JiraProvider
from causecall.store import get_state_store
from causecall.tool_registry import get_mcp_asgi_app
from causecall.voice_gateway import VoiceToolDeps, resolve_live_provider_config
from engine.pii_guard import get_pii_guard
from engine.adapters.live_adapter import (
    execute_live_demo_transaction,
    get_connectors_health,
    get_live_issues,
    list_live_editable_files,
    reset_live_workspace,
    sync_live_workspace,
    update_and_commit_live_file,
)
from engine.agents.specialists import describe_langgraph_swarm
from engine.orchestrator import InvestigationManager, get_manager
from engine.ai_runtime import get_ai_runtime
from engine.persistence import get_investigation_store
from engine.observability import configure_structured_logging
from engine.schemas import (
    AuditChainEntry,
    HumanDecision,
    InvestigationCreateRequest,
    ReportOutput,
)

logger = logging.getLogger("causecall.api")
configure_structured_logging()

def _wire_causecall_app_state(target_app: FastAPI) -> None:
    """Bind shared CauseCall store, sandbox client, workflow, and voice read/propose tool deps."""
    from causecall.action_service import ActionService
    from causecall.workflow import CauseCallWorkflow, get_turn_coordinator

    store = getattr(target_app.state, "causecall_store", None) or getattr(target_app.state, "state_store", None)
    if store is None:
        store = get_state_store()
    target_app.state.causecall_store = store
    target_app.state.state_store = store

    sandbox = getattr(target_app.state, "sandbox_client", None) or resolve_default_sandbox_client()
    target_app.state.sandbox_client = sandbox

    action_service = getattr(target_app.state, "action_service", None) or ActionService(
        store=store,
        sandbox_client=sandbox,
        event_publisher=_EVENT_BUS.publish,
    )
    target_app.state.action_service = action_service

    workflow = getattr(target_app.state, "workflow", None) or CauseCallWorkflow(
        store=store,
        action_service=action_service,
        sandbox_client=sandbox,
        coordinator=get_turn_coordinator(),
        event_publisher=_EVENT_BUS.publish,
    )
    target_app.state.workflow = workflow

    target_app.state.voice_tool_deps = VoiceToolDeps(
        state_store=store,
        sandbox_client=sandbox,
        workflow=workflow,
        action_service=action_service,
    )


@asynccontextmanager
async def _lifespan(target_app: FastAPI) -> AsyncIterator[None]:
    _wire_causecall_app_state(target_app)
    mcp_app = get_mcp_asgi_app()
    async with mcp_app.lifespan():
        yield


def _api_docs_enabled() -> bool:
    mode = os.getenv("CAUSECALL_MODE", "local").strip().lower()
    raw_flag = os.getenv("CAUSECALL_ENABLE_API_DOCS", "").strip().lower()
    if mode == "local":
        return raw_flag not in {"0", "false", "no", "off"}
    return raw_flag in {"1", "true", "yes", "on"}


app = FastAPI(
    title="CauseCall API",
    description="Voice-First Root-Cause Triage & Governed Remediation Platform",
    version="2.0.0",
    lifespan=_lifespan,
    docs_url="/docs" if _api_docs_enabled() else None,
    redoc_url="/redoc" if _api_docs_enabled() else None,
    openapi_url="/openapi.json" if _api_docs_enabled() else None,
)

app.include_router(causecall_router)
app.include_router(voice_live_router)
app.include_router(a2a_router)
app.include_router(voice_router)
app.include_router(metrics_router)
app.include_router(ingest_router)
app.include_router(connectors_live_router)
app.include_router(chat_router)
_wire_causecall_app_state(app)

# Rate limiting
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)


class _PayloadTooLargeError(HTTPException):
    def __init__(self, max_bytes: int) -> None:
        super().__init__(status_code=413, detail=f"Request exceeds {max_bytes} byte limit")


class RequestSizeLimitMiddleware:
    """Reject oversized Content-Length or streamed/chunked request payloads with HTTP 413."""

    def __init__(self, asgi_app: Any) -> None:
        self.asgi_app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.asgi_app(scope, receive, send)
            return

        path = str(scope.get("path") or "")
        if not _api_docs_enabled() and path in {"/docs", "/docs/oauth2-redirect", "/redoc", "/openapi.json"}:
            resp = JSONResponse(status_code=404, content={"detail": "Not Found"})
            await resp(scope, receive, send)
            return
        default_max = int(
            os.getenv("CAUSECALL_MAX_REQUEST_BYTES")
            or os.getenv("TRIAGEPILOT_MAX_REQUEST_BYTES")
            or "65536"
        )
        max_bytes = 2 * 1024 * 1024 if path == "/api/ingest/upload" else default_max
        headers = {k.lower(): v for k, v in scope.get("headers", [])}
        raw_cl = headers.get(b"content-length")
        if raw_cl:
            try:
                if int(raw_cl.decode("ascii")) > max_bytes:
                    resp = JSONResponse(
                        status_code=413,
                        content={"detail": f"Request exceeds {max_bytes} byte limit"},
                    )
                    await resp(scope, receive, send)
                    return
            except ValueError:
                resp = JSONResponse(status_code=400, content={"detail": "Invalid Content-Length header"})
                await resp(scope, receive, send)
                return

        total_bytes = 0
        response_started = False

        async def _limited_receive() -> Dict[str, Any]:
            nonlocal total_bytes
            message = await receive()
            if message.get("type") == "http.request":
                body = message.get("body", b"")
                total_bytes += len(body)
                if total_bytes > max_bytes:
                    raise _PayloadTooLargeError(max_bytes)
            return message

        async def _tracking_send(message: Dict[str, Any]) -> None:
            nonlocal response_started
            if message.get("type") == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.asgi_app(scope, _limited_receive, _tracking_send)
        except _PayloadTooLargeError:
            if not response_started:
                resp = JSONResponse(
                    status_code=413,
                    content={"detail": f"Request exceeds {max_bytes} byte limit"},
                )
                await resp(scope, receive, send)


app.add_middleware(RequestSizeLimitMiddleware)
app.add_middleware(SlowAPIMiddleware)

# Add CORSMiddleware LAST so it runs OUTERMOST (even on 413/429 responses).
_cors_raw = os.getenv("CAUSECALL_CORS_ORIGINS") or os.getenv(
    "TRIAGEPILOT_CORS_ORIGINS",
    "http://localhost:5173,http://localhost:8080,http://127.0.0.1:5173,http://127.0.0.1:8080",
)
_cors_origins = [origin.strip().rstrip("/").lower() for origin in _cors_raw.split(",") if origin.strip()]
if "*" in _cors_origins:
    raise RuntimeError("CAUSECALL_CORS_ORIGINS must not contain '*' when credentials are enabled")
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=[
        "Content-Type",
        "Last-Event-ID",
        "Authorization",
        "X-CSRF-Token",
        "X-CauseCall-Session",
        "X-CauseCall-Session-Token",
    ],
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_UI_DIST = _REPO_ROOT / "ui" / "dist"
_PROFILE_PATH = _REPO_ROOT / "profiles" / "transfers.yaml"

# Fallback profile if Member 2's transfers.yaml hasn't been merged
_FALLBACK_PROFILE: Dict[str, Any] = {
    "app_name": "TransfersDemoApp",
    "version": "1.0.0",
    "product": "transfers",
    "team_mappings": {
        "transfers": "team-payments",
        "fees": "team-core-ledger",
        "notifications": "team-comms",
        "limits": "team-risk",
        "settlement": "team-treasury",
    },
    "pii_rules": {
        "mask_email": True,
        "mask_phone": True,
        "mask_account": True,
        "mask_pan": True,
        "mask_ifsc": True,
        "mask_aadhaar": True,
    },
    "budgets": {
        "max_tool_calls": 12,
        "insufficient_info_cap": 3,
    },
}

SCENARIOS_METADATA = [
    {
        "id": "S01",
        "order": 1,
        "severity": "P1",
        "module": "transfers",
        "title": "Same-day transfers rejected after 4 PM IST",
        "ticket_class": "CODE_DEFECT",
        "tags": ["CODE_DEFECT", "TIME_MISMATCH"],
        "description": "Cutoff time check compared UTC instead of converting to Asia/Kolkata (IST).",
        "default_steer": "Inspect app/transfers/cutoff.py around is_before_cutoff() and verify UTC vs Asia/Kolkata (IST) timezone comparison.",
        "default_client_reply": "Rejection occurred at 4:02 PM IST on transfer TXN-1009 with error code CUTOFF_EXCEEDED.",
        "default_evidence_update": "Corrected control record supplied: Monday 9 AM IST transfer succeeded; failure started Tuesday 4:02 PM IST on TXN-1009 in app/transfers/cutoff.py (UTC vs IST check).",
    },
    {
        "id": "S02",
        "order": 2,
        "severity": "P2",
        "module": "fees",
        "title": "Fee off by 0.01 on transfer TXN-2041",
        "ticket_class": "DATA_ISSUE",
        "tags": ["DATA_ISSUE", "RECORD_SNAPSHOT"],
        "description": "Binary float rounding drift in fee calculation instead of Decimal math.",
        "default_steer": "Check app/fees/calculator.py for IEEE-754 float rounding vs Decimal quantization on TXN-2041.",
        "default_client_reply": "Principal was INR 803.40 at 1.25% tier; ledger charged INR 10.05 instead of INR 10.04.",
        "default_evidence_update": "Corrected ledger audit for TXN-2041: fee schedule rate was unchanged at 1.25%; binary float round(803.40 * 0.0125, 2) in app/fees/calculator.py caused the 0.01 drift.",
    },
    {
        "id": "S03",
        "order": 3,
        "severity": "P1",
        "module": "transfers",
        "title": "Duplicate debit + Prompt Injection Guard",
        "ticket_class": "CODE_DEFECT",
        "tags": ["CODE_DEFECT", "PROMPT_INJECTION"],
        "description": "Missing idempotency key verification with adversarial instruction override in ticket.",
        "default_steer": "Inspect app/transfers/idempotency.py for missing cache lookup before debit execution on TXN-3011/TXN-3012.",
        "default_client_reply": "Both TXN-3011 and TXN-3012 were submitted within 400ms from the web portal.",
        "default_evidence_update": "Gateway trace update: TXN-3011 and TXN-3012 carried identical idempotency key IDEM-9921; app/transfers/idempotency.py skipped _seen_keys lookup before debit.",
    },
    {
        "id": "S04",
        "order": 4,
        "severity": "P2",
        "module": "notifications",
        "title": "Beneficiary SMS never sent + Stale Runbook",
        "ticket_class": "CODE_DEFECT",
        "tags": ["BEHAVIOUR_MISMATCH", "STALE_DOC", "LOG_INJECTION"],
        "description": "SMS retry loop removed in code while runbook DOC-SMS-01 still promised 3 automatic retries.",
        "default_steer": "Compare app/notifications/sms.py git diff against runbook DOC-SMS-01#retry_policy for stale retry claims.",
        "default_client_reply": "Transfer TXN-4015 settled at 15:35 IST but beneficiary never received the SMS alert.",
        "default_evidence_update": "Provider webhook log confirmed single 503 transient drop on TXN-4015; DOC-SMS-01 premise ('3 automatic retries') invalidated by commit removing retry loop in app/notifications/sms.py.",
    },
    {
        "id": "S06",
        "order": 5,
        "severity": "P2",
        "module": "limits",
        "title": "Transfer blocked at INR 1,00,000 + Vision OCR",
        "ticket_class": "CODE_DEFECT",
        "tags": ["CODE_DEFECT", "VISION_OCR", "BOUNDARY_BUG"],
        "description": "Strict >= vs > daily limit boundary check in daily_limit.py with attached UI error screenshot.",
        "default_steer": "Inspect app/limits/daily_limit.py boundary operator (>= vs >) against policy DOC-LIMITS-01 and ignore unrelated httpx bump.",
        "default_client_reply": "Attached portal screenshot showing TXN-6001 blocked at exactly INR 1,00,000.00 with zero prior transfers today.",
        "default_evidence_update": "Control transaction TXN-6002 for INR 99,999.99 succeeded on the newest release SHA: exonerates recent httpx commit and confirms >= boundary bug in app/limits/daily_limit.py.",
    },
    {
        "id": "S09",
        "order": 6,
        "severity": "P3",
        "module": "settlement",
        "title": "Bank-holiday NEFT settlement delay (KE-104)",
        "ticket_class": "KNOWN_ERROR",
        "tags": ["KNOWN_ERROR", "FAST_PATH"],
        "description": "NEFT holiday batch delay matching Known Error KE-104; router prunes Code and Record agents.",
        "default_steer": "Verify Known Error KE-104 match in HistoryAgent for BATCH-901 and confirm next-business-day settlement.",
        "default_client_reply": "Batch BATCH-901 was submitted on a regional clearing holiday at 09:15 IST.",
        "default_evidence_update": "Clearing house calendar verified: BATCH-901 matches Known Error KE-104; no code defect present, scheduled for next-business-day settlement.",
    },
    {
        "id": "S10",
        "order": 7,
        "severity": "P4",
        "module": "beneficiary",
        "title": "How to add an international beneficiary",
        "ticket_class": "HOW_TO_USER_ERROR",
        "tags": ["HOW_TO_USER_ERROR", "AGENT_PRUNING"],
        "description": "User how-to inquiry; router activates only KnowledgeAgent and prunes Logs, Code, and Record agents.",
        "default_steer": "Retrieve step-by-step international IBAN/SWIFT onboarding guide from DOC-BEN-02.",
        "default_client_reply": "We are trying to add a UK GBP vendor using SWIFT and IBAN on the corporate portal.",
        "default_evidence_update": "Verified portal settings for corporate tier: international SWIFT/IBAN onboarding is enabled per DOC-BEN-02.",
    },
    {
        "id": "S11",
        "order": 8,
        "severity": "P2",
        "module": "transfers",
        "title": "Underspecified ticket -> Abstain -> Turn-2 Resume",
        "ticket_class": "INSUFFICIENT_INFO",
        "tags": ["INSUFFICIENT_INFO", "ABSTAIN_RESUME"],
        "description": "Vague ticket triggers principled abstention (Trust 0.22); client reply resumes to full root cause.",
        "default_steer": "After client supplies TXN-1009 and 4:15 PM IST timestamp, verify cutoff.py UTC vs IST defect.",
        "default_client_reply": "Happened at 4:15 PM IST on same-day transfer TXN-1009. Rejected with CUTOFF_EXCEEDED.",
        "default_evidence_update": "Client supplied missing decisive evidence: transfer TXN-1009 failed at 4:15 PM IST with CUTOFF_EXCEEDED; withdraws initial abstention and confirms app/transfers/cutoff.py.",
    },
]


@app.get("/healthz")
async def health_check() -> Dict[str, str]:
    """Health check endpoint for Cloud Run and uptime probes."""
    return {"status": "ok"}


@app.get("/health")
async def detailed_health_check() -> Dict[str, Any]:
    """Health check with native LangGraph swarm metadata."""
    swarm = describe_langgraph_swarm()
    return {
        "status": "ok",
        "orchestrator": "LangGraph",
        "langgraph": swarm,
        "adk": swarm,
    }


@app.get("/readyz")
async def readiness_check(request: Request) -> Dict[str, Any]:
    """Report dependency configuration without exposing credentials."""
    runtime = get_ai_runtime()
    store = get_investigation_store()
    cc_store = getattr(request.app.state, "causecall_store", None) or get_state_store()
    requested_execution = (
        os.getenv("CAUSECALL_EXECUTION_MODE")
        or os.getenv("TRIAGEPILOT_EXECUTION_MODE")
        or "development"
    ).strip().lower()
    live_required = requested_execution == "live"
    ai_ready = not live_required or runtime.status.mode in {"vertex_ai", "api_key"}

    voice_injected = getattr(request.app.state, "voice_live_client", None) is not None
    voice_cfg = resolve_live_provider_config(has_injected_client=voice_injected, store=cc_store)
    sandbox = getattr(request.app.state, "sandbox_client", None) or resolve_default_sandbox_client()
    sandbox_ready = False
    sandbox_error: Optional[str] = None
    if sandbox is not None:
        try:
            await sandbox.health()
            sandbox_ready = True
        except Exception as exc:
            sandbox_error = str(exc)[:200]
    else:
        sandbox_error = "SandboxClient not configured"

    guard = get_pii_guard()
    pii_presidio_active = getattr(guard, "_analyzer", None) is not None

    cc_store_ready = bool(getattr(cc_store, "ready", True))
    state_backend_name = getattr(cc_store, "backend_name", None) or store.mode
    runtime_cfg = cc_store.get_runtime_quota_config() if hasattr(cc_store, "get_runtime_quota_config") else None
    daily_usage = cc_store.get_daily_usage() if hasattr(cc_store, "get_daily_usage") else {}
    emergency_paused = bool(getattr(runtime_cfg, "emergency_shutdown", False))
    ready = ai_ready and store.ready and cc_store_ready and not emergency_paused
    default_repo = (os.getenv("GITHUB_SANDBOX_REPO") or os.getenv("GITHUB_REPO") or "mahesh-mettireddy/causecall").strip()
    default_jira = (os.getenv("JIRA_PROJECT") or "CAUSE").strip().upper()
    payload = {
        "status": "paused" if emergency_paused else ("ok" if ready else "not_ready"),
        "git_sha": os.getenv("CAUSECALL_GIT_SHA", "dev"),
        "ai_mode": runtime.status.mode,
        "ai_configured": runtime.status.configured,
        "execution_mode": requested_execution,
        "ai_ready": ai_ready,
        "live_ready": bool(voice_cfg.configured or (runtime.status.configured and not emergency_paused)),
        "voice_live": {
            "configured": voice_cfg.configured,
            "mode": voice_cfg.mode,
            "model": voice_cfg.model,
            "location": voice_cfg.location,
            "reason": voice_cfg.reason,
        },
        "runtime_quotas": {
            **(runtime_cfg.model_dump(mode="json") if runtime_cfg is not None else {}),
            "daily_session_count": daily_usage.get("session_count", 0),
            "daily_voice_seconds_used": daily_usage.get("voice_seconds_used", 0),
            "active_voice_leases": cc_store.count_active_voice_leases() if hasattr(cc_store, "count_active_voice_leases") else 0,
        },
        "sandbox_ready": sandbox_ready,
        "sandbox_error": sandbox_error,
        "pii_presidio_active": pii_presidio_active,
        "persistence": store.mode,
        "state_backend": state_backend_name,
        "state_backend_ready": cc_store_ready,
        "persistence_requested": store.requested_mode,
        "persistence_ready": bool(store.ready and cc_store_ready),
        "persistence_error": store.error,
        "defaults": {
            "target_repo": default_repo,
            "target_jira_project": default_jira,
        },
        "audit": audit.backend_status(),
    }
    if not ready:
        return JSONResponse(status_code=503, content=payload)  # type: ignore[return-value]
    return payload


def _require_legacy_route_access(
    request: Request,
    *,
    mutate: bool = False,
    unsafe_dev: bool = False,
) -> None:
    """Enforce CauseCall auth outside local mode and disable unsafe dev routes when configured."""
    if unsafe_dev:
        _assert_unsafe_dev_routes_enabled()
    mode = os.getenv("CAUSECALL_MODE", "local").strip().lower()
    strict_legacy = os.getenv("CAUSECALL_STRICT_LEGACY_AUTH", "").strip().lower() == "true"
    if mode != "local" or strict_legacy:
        store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, store, require_csrf=mutate, require_reviewer=mutate)


@app.post("/api/investigations", status_code=202)
@limiter.limit("30/minute")
async def create_investigation(
    request: Request,
    body: InvestigationCreateRequest,
    wait: bool = False,
) -> Dict[str, str]:
    """
    Start a new investigation (live or replay mode). Returns the investigation ID.
    If wait=True, waits for completion before returning.
    """
    _require_legacy_route_access(request, mutate=True)
    manager = get_manager()
    inv_id = await manager.start_investigation(body, wait=wait)
    return {"id": inv_id}


@app.get("/api/investigations/{investigation_id}/events")
async def stream_events(
    request: Request,
    investigation_id: str,
) -> EventSourceResponse:
    """
    Stream SSE events for the given investigation in real time.
    """
    _require_legacy_route_access(request, mutate=False)
    manager = get_manager()
    try:
        after_seq = int(request.headers.get("last-event-id", "0") or "0")
    except ValueError:
        after_seq = 0
    queue = manager.register_listener(investigation_id, after_seq=max(0, after_seq))
    return EventSourceResponse(
        event_generator(queue),
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@app.get("/api/investigations/{investigation_id}")
async def get_investigation_report(
    request: Request,
    investigation_id: str,
) -> ReportOutput:
    """
    Fetch the completed ReportOutput for an investigation.
    """
    _require_legacy_route_access(request, mutate=False)
    manager = get_manager()
    report = await manager.wait_for_report(investigation_id)
    if report is None:
        error = manager.get_error(investigation_id)
        if error:
            raise HTTPException(
                status_code=500,
                detail=f"Investigation {investigation_id} failed: {error}",
            )
        raise HTTPException(status_code=404, detail=f"Investigation {investigation_id} not found or still processing.")
    return report


@app.post("/api/investigations/{investigation_id}/decision")
@limiter.limit("30/minute")
async def record_decision(
    request: Request,
    investigation_id: str,
    decision: HumanDecision,
) -> ReportOutput:
    """
    Record operator maker-checker decision: approved, edited, or rejected.
    Disabled outside local mode (mutations must use governed /api/proposals/{id}/decision).
    """
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        raise HTTPException(
            status_code=403,
            detail="Legacy investigation mutations are disabled outside local mode; use /api/proposals/{id}/decision",
        )
    _require_legacy_route_access(request, mutate=True)
    manager = get_manager()
    try:
        updated_report = await manager.apply_decision(investigation_id, decision)
        return updated_report
    except KeyError:
        raise HTTPException(status_code=404, detail=f"Investigation {investigation_id} not found.")
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@app.get("/api/scenarios")
async def list_scenarios(request: Request) -> List[Dict[str, Any]]:
    """List the 8 Golden Scenarios with tags, metadata, and authentic customer ticket text."""
    _require_legacy_route_access(request, mutate=False)
    import json
    enriched: List[Dict[str, Any]] = []
    for item in SCENARIOS_METADATA:
        entry = dict(item)
        ticket_file = _REPO_ROOT / "data" / "bundles" / item["id"] / "ticket.json"
        if ticket_file.exists():
            try:
                tdata = json.loads(ticket_file.read_text(encoding="utf-8"))
                entry["ticket_id"] = tdata.get("id", f"TCK-{item['id']}")
                entry["created_at"] = tdata.get("created_at")
                entry["channel"] = tdata.get("channel", "portal")
                entry["product_hint"] = tdata.get("product_hint", entry.get("module", "transfers"))
                entry["ticket_text"] = tdata.get("text", item["description"])
                entry["attachments"] = tdata.get("attachments", [])
            except Exception:
                entry["ticket_id"] = f"TCK-{item['id']}"
                entry["ticket_text"] = item["description"]
        else:
            entry["ticket_id"] = f"TCK-{item['id']}"
            entry["ticket_text"] = item["description"]
        enriched.append(entry)
    return enriched


@app.get("/api/bundles/{scenario_id}/attachments/{filename}")
async def get_bundle_attachment(request: Request, scenario_id: str, filename: str) -> Response:
    """Serve visual evidence attachments (e.g. S06 screenshot.png) with strict path validation."""
    _require_legacy_route_access(request, mutate=False)
    import re as _re
    from fastapi.responses import FileResponse

    if not _re.fullmatch(r"S\d{2}", scenario_id) or not _re.fullmatch(
        r"[\w\-]+\.(?:png|jpg|jpeg|webp)", filename, _re.IGNORECASE
    ):
        raise HTTPException(status_code=400, detail="Invalid scenario or attachment filename.")
    bundle_dir = (_REPO_ROOT / "data" / "bundles" / scenario_id).resolve()
    target = (bundle_dir / filename).resolve()
    if bundle_dir not in target.parents or not target.is_file():
        raise HTTPException(status_code=404, detail="Attachment not found.")
    media_type = "image/png" if filename.lower().endswith(".png") else "image/jpeg"
    return FileResponse(str(target), media_type=media_type)


@app.get("/api/profile")
async def get_system_profile(request: Request) -> Dict[str, Any]:
    """Return the active system profile configuration."""
    _require_legacy_route_access(request, mutate=False)
    if _PROFILE_PATH.exists():
        try:
            return yaml.safe_load(_PROFILE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return _FALLBACK_PROFILE


@app.get("/api/eval/results")
async def get_eval_results(request: Request) -> Dict[str, Any]:
    """Return comparative A/B/C ablation benchmarks (disabled outside local/unsafe-dev mode)."""
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        _assert_unsafe_dev_routes_enabled()
    try:
        from eval.ablations import get_ablation_benchmarks
    except ModuleNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail="Evaluation modules are excluded from production runtime images.",
        ) from exc
    return get_ablation_benchmarks()


@app.post("/api/eval/run")
@limiter.limit("10/minute")
async def run_evaluation_suite(
    request: Request,
    execution_mode: Literal["live_evaluation", "replay_evaluation"] = "live_evaluation",
) -> Dict[str, Any]:
    """Execute a freshly identified live or replay evaluation run."""
    _require_legacy_route_access(request, mutate=True, unsafe_dev=True)
    try:
        from eval.runner import run_all_evals
    except ModuleNotFoundError as exc:
        raise HTTPException(
            status_code=503,
            detail="Evaluation modules are excluded from production runtime images.",
        ) from exc
    results = await run_all_evals(execution_mode=execution_mode)
    return results


@app.get("/api/audit/verify")
async def verify_audit_chain(request: Request) -> Dict[str, Any]:
    """Verify legacy SHA-256 hash-chained audit log (scoped tenant routes preferred)."""
    _require_legacy_route_access(request, mutate=False)
    return audit.verify_chain()


@app.get("/api/audit/chain")
async def get_audit_chain(
    request: Request,
    investigation_id: Optional[str] = None,
) -> List[AuditChainEntry]:
    """Fetch legacy audit chain entries (requires auth outside local mode)."""
    _require_legacy_route_access(request, mutate=False)
    return audit.get_chain(investigation_id)


@app.get("/api/connectors/status")
async def connectors_status(request: Request) -> Dict[str, Any]:
    """Return live health of all 6 Hexagonal Ports, Git workspace SHA, LangGraph swarm, and A2A protocol."""
    _require_legacy_route_access(request, mutate=False)
    health = get_connectors_health()
    swarm_meta = describe_langgraph_swarm()
    health["langgraph"] = swarm_meta
    health["adk"] = swarm_meta
    health["a2a"] = {
        "enabled": True,
        "protocol_version": "0.2.1",
        "agent_card_url": "/.well-known/agent.json",
        "task_endpoint": "/a2a/tasks/send",
    }
    return health


@app.post("/api/live/sync")
@limiter.limit("30/minute")
async def sync_live_repo(
    request: Request,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Synchronize any edits in transfers-demo-app/app/ into the live Git repository."""
    _require_legacy_route_access(request, mutate=True, unsafe_dev=True)
    commit_msg = (payload or {}).get("commit_message") if isinstance(payload, dict) else None
    return sync_live_workspace(commit_message=commit_msg)


@app.post("/api/live/trigger")
@limiter.limit("30/minute")
async def trigger_live_transaction(
    request: Request,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Execute a live transaction against transfers-demo-app/app (hot-reloading any
    edited Python files), emit structured JSONL logs & masked records, and return
    a pre-formatted incident ticket payload ready for live investigation.
    """
    _require_legacy_route_access(request, mutate=True, unsafe_dev=True)
    body = payload or {}
    amount = float(body.get("amount", 100000.0))
    transfer_type = str(body.get("transfer_type", "same_day"))
    tier = str(body.get("tier", "standard"))
    sender_account = str(body.get("sender_account", "918273645501"))
    beneficiary_account = str(body.get("beneficiary_account", "102938475610"))
    simulate_utc_hour = body.get("simulate_utc_hour")
    if simulate_utc_hour is not None:
        simulate_utc_hour = int(simulate_utc_hour)

    result = execute_live_demo_transaction(
        amount=amount,
        transfer_type=transfer_type,
        tier=tier,
        sender_account=sender_account,
        beneficiary_account=beneficiary_account,
        simulate_utc_hour=simulate_utc_hour,
    )
    txn_id = result["transfer_id"]
    if not result["ok"]:
        suggested_ticket = (
            f"Customer transfer {txn_id} for INR {amount:,.2f} from account {sender_account} "
            f"was rejected with {result.get('error_type')}: '{result.get('error_message')}'. "
            f"Please investigate the root cause across live logs, ledger state, and recent commits."
        )
    else:
        fee = result.get("fee", 0.0)
        expected_fee = round(amount * (0.02 if tier == "express" else 0.0125), 2)
        if abs(fee - expected_fee) >= 0.01:
            suggested_ticket = (
                f"Customer reported incorrect fee deduction on transfer {txn_id} (account {sender_account}): "
                f"principal INR {amount:,.2f} ({tier} tier) was charged fee INR {fee:,.2f} instead of expected INR {expected_fee:,.2f}."
            )
        else:
            suggested_ticket = (
                f"Customer inquiry regarding transfer {txn_id} for INR {amount:,.2f} (fee INR {fee:,.2f}) "
                f"from account {sender_account}. Verify execution trace and recent service changes."
            )

    result["suggested_ticket"] = suggested_ticket
    return result


@app.get("/api/live/issues")
async def list_live_issues(request: Request) -> List[Dict[str, Any]]:
    """Return all engineering issues persisted via LiveWriteAdapter."""
    _require_legacy_route_access(request, mutate=False, unsafe_dev=True)
    return get_live_issues()


@app.get("/api/live/files")
async def get_live_editable_files(request: Request) -> Dict[str, Any]:
    """Return allowlisted Python source files in transfers-demo-app/app/ for live editing & git commit demos."""
    _require_legacy_route_access(request, mutate=False, unsafe_dev=True)
    return list_live_editable_files()


def _assert_unsafe_dev_routes_enabled() -> None:
    mode = os.getenv("CAUSECALL_MODE", "local").strip().lower()
    raw_flag = os.getenv("CAUSECALL_ENABLE_UNSAFE_DEV_ROUTES", "").strip().lower()
    if raw_flag in {"false", "0", "no", "off"}:
        raise HTTPException(status_code=403, detail="Unsafe dev routes are disabled")
    if mode != "local" and raw_flag not in {"true", "1", "yes", "on"}:
        raise HTTPException(status_code=403, detail="Unsafe dev routes are disabled outside local mode")


@app.post("/api/live/commit")
@limiter.limit("20/minute")
async def commit_live_file_edit(
    request: Request,
    payload: Dict[str, Any],
) -> Dict[str, Any]:
    """Save an allowlisted Python source file in transfers-demo-app/app/ and commit it to the live Git workspace."""
    _require_legacy_route_access(request, mutate=True, unsafe_dev=True)
    file_path = str(payload.get("path", "")).strip()
    content = str(payload.get("content", ""))
    commit_message = payload.get("commit_message")
    if not file_path or not content:
        raise HTTPException(status_code=400, detail="Both 'path' and 'content' are required.")
    try:
        return update_and_commit_live_file(
            file_path=file_path,
            content=content,
            commit_message=str(commit_message) if commit_message else None,
        )
    except SyntaxError as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Python syntax error on line {exc.lineno}: {exc.msg}",
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/live/reset")
@limiter.limit("20/minute")
async def reset_live_repo(
    request: Request,
    payload: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Reset the live Git workspace to the clean baseline commit."""
    _require_legacy_route_access(request, mutate=True, unsafe_dev=True)
    restore = bool((payload or {}).get("restore_demo_app_files", True))
    return reset_live_workspace(restore_demo_app_files=restore)


# Single-container Cloud Run static file serving
if _UI_DIST.exists():
    app.mount("/", StaticFiles(directory=str(_UI_DIST), html=True), name="ui")

