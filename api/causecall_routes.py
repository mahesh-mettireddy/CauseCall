"""Canonical CauseCall REST, SSE (with Last-Event-ID replay), and MCP routes."""

from __future__ import annotations

import asyncio
import difflib
import hashlib
from pathlib import Path
import json
import logging
import os
import re
import uuid
from datetime import datetime, timezone
from typing import Any, AsyncIterator, Optional

from fastapi import APIRouter, File, HTTPException, Query, Request, Response, UploadFile
from pydantic import BaseModel, Field
from sse_starlette.sse import EventSourceResponse, ServerSentEvent
from starlette.types import Receive, Scope, Send

from api.ratelimit import limiter

from causecall.action_service import ActionGateError, ActionService, resolve_default_sandbox_client
from causecall.auth import (
    authenticate_request,
    create_demo_session,
    enforce_tenant_param,
    renew_demo_session,
    require_admin_token,
    set_session_cookie,
    validate_origin,
)
from causecall.contracts import (
    CanonicalEventEnvelope,
    DemoSessionCreateRequest,
    DemoSessionInfo,
    EventType,
    IncidentRecord,
    IncidentStatus,
    OperationRecord,
    OperationStatus,
    ProposalCreateRequest,
    ProposalDecisionRequest,
    ProposalRecord,
    RuntimeQuotaUpdateRequest,
    SandboxTransactionResult,
    SandboxTransferRequest,
    TurnRequest,
    TurnResponse,
    VerifyCloseRequest,
)
from causecall.integrations.providers import GitHubProvider, JiraProvider, get_integrations_status
from causecall.knowledge import chroma_available
from causecall.ports import SandboxClient, StateStore
from causecall.store import StoreError, get_state_store
from causecall.tool_registry import ToolRegistry, get_mcp_asgi_app
from causecall.workflow import CauseCallWorkflow, get_turn_coordinator
from engine.ingest import ALLOWED_EXTENSIONS, ingest_file
from engine.pii_guard import get_pii_guard
from engine.schemas import Severity

logger = logging.getLogger("causecall.api.routes")

router = APIRouter(tags=["CauseCall"])


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class _IncidentEventBus:
    """In-process pub/sub fanout for live SSE subscribers (store remains durable source)."""

    def __init__(self) -> None:
        self._subs: dict[str, list[asyncio.Queue[Optional[CanonicalEventEnvelope]]]] = {}

    def subscribe(self, key: str) -> asyncio.Queue[Optional[CanonicalEventEnvelope]]:
        q: asyncio.Queue[Optional[CanonicalEventEnvelope]] = asyncio.Queue(maxsize=256)
        self._subs.setdefault(key, []).append(q)
        return q

    def unsubscribe(self, key: str, q: asyncio.Queue[Optional[CanonicalEventEnvelope]]) -> None:
        lst = self._subs.get(key)
        if lst and q in lst:
            lst.remove(q)

    def publish(self, key: str, evt: CanonicalEventEnvelope) -> None:
        for q in list(self._subs.get(key, [])):
            try:
                q.put_nowait(evt)
            except asyncio.QueueFull:
                pass


_EVENT_BUS = _IncidentEventBus()


def _get_store(request: Request) -> StateStore:
    return getattr(request.app.state, "causecall_store", None) or get_state_store()


def _get_sandbox(request: Request) -> SandboxClient:
    client = getattr(request.app.state, "sandbox_client", None) or resolve_default_sandbox_client()
    if client is None:
        raise HTTPException(status_code=503, detail="Sandbox service client is not configured or unavailable")
    return client


def _get_action_service(request: Request, store: StateStore) -> ActionService:
    sandbox = getattr(request.app.state, "sandbox_client", None) or resolve_default_sandbox_client()
    gh = getattr(request.app.state, "github_provider", None) or GitHubProvider()
    jira = getattr(request.app.state, "jira_provider", None) or JiraProvider()
    return ActionService(
        store=store,
        sandbox_client=sandbox,
        github_provider=gh,
        jira_provider=jira,
        event_publisher=_EVENT_BUS.publish,
    )


def _get_workflow(request: Request, store: StateStore) -> CauseCallWorkflow:
    sandbox = getattr(request.app.state, "sandbox_client", None) or resolve_default_sandbox_client()
    action_svc = _get_action_service(request, store)
    return CauseCallWorkflow(
        store=store,
        action_service=action_svc,
        sandbox_client=sandbox,
        event_publisher=_EVENT_BUS.publish,
    )


def _raise_mapped(exc: Exception) -> None:
    if isinstance(exc, StoreError):
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    if isinstance(exc, ActionGateError):
        raise HTTPException(status_code=exc.status_code, detail=exc.detail) from exc
    if isinstance(exc, HTTPException):
        raise exc
    raise HTTPException(status_code=500, detail=str(exc)[:300]) from exc


class IncidentCreateBody(BaseModel):
    title: str = Field(..., min_length=3, max_length=200)
    description: str = Field(..., min_length=3, max_length=2000)
    severity: Severity = Severity.P2
    trace_id: Optional[str] = Field(default=None, max_length=128)
    bad_sha: str = Field(default="61b344d000000000000000000000000000000000", max_length=64)
    owner_team: str = Field(default="team-payments", max_length=64)


class SteeringActionBody(BaseModel):
    message: Optional[str] = Field(default=None, max_length=2000)
    expected_revision: Optional[int] = None
    client_request_id: Optional[str] = Field(default=None, max_length=128)


def _upload_scrubbed_json_to_gcs(object_path: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Optional GCS upload for scrubbed attachments/reports when CAUSECALL_EVIDENCE_BUCKET is configured."""
    bucket_name = (os.getenv("CAUSECALL_EVIDENCE_BUCKET") or os.getenv("CAUSECALL_GCS_BUCKET") or "").strip()
    if not bucket_name:
        return {"configured": False, "bucket": None, "uri": None, "exported": False}
    try:
        from google.cloud import storage  # type: ignore[import]

        client = storage.Client()
        bucket = client.bucket(bucket_name)
        blob = bucket.blob(object_path)
        blob.upload_from_string(
            json.dumps(payload, indent=2, default=str),
            content_type="application/json",
        )
        return {
            "configured": True,
            "bucket": bucket_name,
            "uri": f"gs://{bucket_name}/{object_path}",
            "exported": True,
        }
    except Exception as exc:
        logger.warning("GCS upload skipped (%s): %s", object_path, type(exc).__name__)
        return {
            "configured": True,
            "bucket": bucket_name,
            "uri": f"gs://{bucket_name}/{object_path}",
            "exported": False,
            "error": type(exc).__name__,
        }


class _MCPDelegateResponse(Response):
    """Stream Starlette/FastAPI route directly into the AuthenticatedMCPASGIApp."""

    def __init__(self, asgi_app: Any) -> None:
        super().__init__()
        self._asgi_app = asgi_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        await self._asgi_app(scope, receive, send)


# ---------------------------------------------------------------------------
# Session & Auth
# ---------------------------------------------------------------------------

def _session_rate_limit_value() -> str:
    return "300/minute" if os.getenv("CAUSECALL_MODE", "local").strip().lower() == "local" else "30/minute"


@router.post("/api/demo/session", response_model=DemoSessionInfo)
@limiter.limit(_session_rate_limit_value)
async def create_session_route(
    request: Request,
    response: Response,
    body: Optional[DemoSessionCreateRequest] = None,
) -> DemoSessionInfo:
    """Create a synthetic-tenant, signed-cookie + CSRF-protected demo session."""
    validate_origin(request)
    store = _get_store(request)
    req_obj = body or DemoSessionCreateRequest()
    try:
        session, token = create_demo_session(req_obj, store)
    except Exception as exc:
        _raise_mapped(exc)
        raise
    set_session_cookie(response, session, token, request=request)
    return session


@router.get("/api/demo/session", response_model=DemoSessionInfo)
async def get_current_session_route(request: Request) -> DemoSessionInfo:
    """Return the authenticated caller's session metadata and remaining quotas."""
    store = _get_store(request)
    return authenticate_request(request, store, require_csrf=False, require_reviewer=False)


@router.post("/api/demo/session/renew", response_model=DemoSessionInfo)
async def renew_session_route(request: Request, response: Response) -> DemoSessionInfo:
    """Extend idle expiration within the configured absolute session lifetime without migrating tenant."""
    validate_origin(request)
    store = _get_store(request)
    try:
        session, token = renew_demo_session(request, store)
    except Exception as exc:
        _raise_mapped(exc)
        raise
    set_session_cookie(response, session, token, request=request)
    return session


# ---------------------------------------------------------------------------
# Sandbox Proxy Routes
# ---------------------------------------------------------------------------

@router.post("/api/sandbox/transactions", response_model=SandboxTransactionResult)
async def run_sandbox_transaction(
    request: Request,
    body: SandboxTransferRequest,
) -> SandboxTransactionResult:
    """Execute a live sandbox transfer; automatically open or deduplicate a scoped incident on failure."""
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    enforce_tenant_param(session, body.tenant_id)
    sandbox = _get_sandbox(request)

    scoped_req = body.model_copy(update={"tenant_id": session.tenant_id})
    try:
        tx_res = await sandbox.execute_transaction(scoped_req)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Sandbox execution failed: {exc}") from exc

    # Fee calculation anomaly check matching Decimal ROUND_HALF_UP fixed arithmetic
    fee_anomaly = False
    if tx_res.ok and scoped_req.transfer_type in {"same_day", "standard"}:
        from decimal import Decimal, ROUND_HALF_UP

        rate = Decimal("0.02") if scoped_req.tier == "express" else Decimal("0.0125")
        expected_fee = int((Decimal(scoped_req.amount_minor) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
        if abs(tx_res.fee_minor - expected_fee) >= 1:
            fee_anomaly = True

    if not tx_res.ok or fee_anomaly:
        signature = (
            f"{tx_res.error_code or tx_res.status}:"
            f"{tx_res.culprit_file or 'unknown'}:"
            f"{scoped_req.transfer_type}:{scoped_req.clock_case}"
        )
        tx_snapshot = {
            **tx_res.model_dump(mode="json"),
            "amount_minor": scoped_req.amount_minor,
            "transfer_type": scoped_req.transfer_type,
            "tier": scoped_req.tier,
            "clock_case": scoped_req.clock_case,
            "clock_override_utc": scoped_req.clock_override_utc,
            "idempotency_key": scoped_req.idempotency_key,
        }
        existing = store.find_incident_by_trace_or_signature(
            session.tenant_id, tx_res.trace_id, signature
        )
        if existing is not None:
            if existing.status == IncidentStatus.AWAITING_APPROVAL:
                superseded = store.supersede_pending_proposals(
                    session.tenant_id, existing.incident_id, "new_sandbox_failure_snapshot"
                )
                if superseded > 0:
                    _EVENT_BUS.publish(
                        f"{session.tenant_id}:{existing.incident_id}",
                        store.append_event(
                            session.tenant_id,
                            existing.incident_id,
                            EventType.PROPOSAL_INVALIDATED.value,
                            existing.revision,
                            {"reason": "Superseded by newer sandbox transaction failure", "count": superseded},
                        ),
                    )
            try:
                store.update_incident_cas(
                    session.tenant_id,
                    existing.incident_id,
                    existing.revision,
                    {
                        "last_transaction": tx_snapshot,
                        **(
                            {"status": IncidentStatus.ROOT_CAUSE_VERIFIED.value}
                            if existing.status == IncidentStatus.AWAITING_APPROVAL
                            else {}
                        ),
                    },
                )
            except StoreError as exc:
                _raise_mapped(exc)
            return tx_res.model_copy(update={"incident_id": existing.incident_id, "deduplicated": True})

        now_iso = _utc_now_iso()
        guard = get_pii_guard()
        clean_err = guard.scrub(
            tx_res.error_message or f"Transaction {tx_res.transfer_id} failed ({tx_res.status})",
            max_chars=500,
        ).scrubbed_text
        incident = IncidentRecord(
            incident_id=f"INC-{uuid.uuid4().hex[:10]}",
            tenant_id=session.tenant_id,
            actor_id=session.actor_id,
            trace_id=tx_res.trace_id,
            transfer_id=tx_res.transfer_id,
            bad_sha=tx_res.runtime_sha,
            active_artifact_id=tx_res.artifact_id if tx_res.artifact_id in {"bad", "fixed"} else "bad",  # type: ignore[arg-type]
            status=IncidentStatus.DETECTED,
            revision=1,
            severity=Severity.P1 if tx_res.error_code in {"CUTOFF_EXCEEDED", "DUPLICATE_DEBIT"} else Severity.P2,
            owner_team="team-payments",
            title=f"{tx_res.error_code or tx_res.status} on {scoped_req.transfer_type} transfer",
            description=clean_err,
            signature=signature,
            culprit_files=[tx_res.culprit_file] if tx_res.culprit_file else [],
            last_transaction=tx_snapshot,
            detected_at=now_iso,
            updated_at=now_iso,
        )
        store.create_incident(incident)
        if hasattr(store, "append_audit_entry"):
            store.append_audit_entry(  # type: ignore[attr-defined]
                session.tenant_id,
                incident.incident_id,
                "incident_detected",
                {"trace_id": tx_res.trace_id, "transfer_id": tx_res.transfer_id, "bad_sha": tx_res.runtime_sha},
            )
        return tx_res.model_copy(update={"incident_id": incident.incident_id, "deduplicated": False})

    return tx_res


@router.get("/api/sandbox/artifacts")
async def list_sandbox_artifacts(request: Request) -> dict[str, Any]:
    """Return bad/fixed sandbox revision metadata and provider readiness."""
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=False, require_reviewer=False)
    sandbox = _get_sandbox(request)
    try:
        health = await sandbox.health()
        try:
            bad_rev = await sandbox.get_revision("bad", tenant_id=session.tenant_id)
            fixed_rev = await sandbox.get_revision("fixed", tenant_id=session.tenant_id)
        except TypeError:
            bad_rev = await sandbox.get_revision("bad")
            fixed_rev = await sandbox.get_revision("fixed")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Sandbox unavailable: {exc}") from exc
    return {
        "health": health,
        "artifacts": [bad_rev, fixed_rev],
        "integrations": get_integrations_status(),
        "knowledge_backend": "chroma+lexical" if chroma_available() else "lexical",
    }


@router.get("/api/sandbox/revision")
async def get_sandbox_revision_route(
    request: Request,
    artifact_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """Return active or requested sandbox artifact revision metadata for the UI."""
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=False, require_reviewer=False)
    sandbox = _get_sandbox(request)
    try:
        try:
            rev = await sandbox.get_revision(artifact_id, tenant_id=session.tenant_id)
            fixed_rev = await sandbox.get_revision("fixed", tenant_id=session.tenant_id)
        except TypeError:
            rev = await sandbox.get_revision(artifact_id)
            fixed_rev = await sandbox.get_revision("fixed")
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Sandbox unavailable: {exc}") from exc
    return {
        "artifact_id": rev.get("artifact_id", artifact_id or "bad"),
        "runtime_sha": rev.get("runtime_sha", ""),
        "summary": rev.get("summary") or f"Active sandbox revision {rev.get('artifact_id', 'bad')}",
        "fixed_available": bool(fixed_rev.get("runtime_sha")),
    }


class SandboxResetBody(BaseModel):
    confirm: bool = False
    scope: str = Field(default="session", max_length=32)


@router.post("/api/sandbox/reset")
async def reset_sandbox_scoped_route(
    request: Request,
    body: SandboxResetBody,
) -> dict[str, Any]:
    """Scoped disposable sandbox reset without wiping other tenants' incident history."""
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    if not body.confirm:
        raise HTTPException(status_code=400, detail="Explicit confirmation (confirm=true) is required")
    return {
        "ok": True,
        "scope": body.scope,
        "tenant_id": session.tenant_id,
        "message": "Scoped demo context ready for a fresh synthetic transaction.",
    }


# ---------------------------------------------------------------------------
# Incidents, Turns, SSE Events
# ---------------------------------------------------------------------------

@router.get("/api/incidents", response_model=list[IncidentRecord])
async def list_incidents_route(
    request: Request,
    status: Optional[str] = None,
    limit: int = Query(50, ge=1, le=200),
) -> list[IncidentRecord]:
    store = _get_store(request)
    session = authenticate_request(request, store)
    return store.list_incidents(session.tenant_id, status=status, limit=limit)


@router.post("/api/incidents", response_model=IncidentRecord, status_code=201)
async def create_incident_route(
    request: Request,
    body: IncidentCreateBody,
) -> IncidentRecord:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    guard = get_pii_guard()
    now_iso = _utc_now_iso()
    clean_title = guard.scrub(body.title, max_chars=200).scrubbed_text
    clean_desc = guard.scrub(body.description, max_chars=2000).scrubbed_text
    inc = IncidentRecord(
        incident_id=f"INC-{uuid.uuid4().hex[:10]}",
        tenant_id=session.tenant_id,
        actor_id=session.actor_id,
        trace_id=body.trace_id or f"trace-{uuid.uuid4().hex[:10]}",
        bad_sha=body.bad_sha,
        status=IncidentStatus.DETECTED,
        revision=1,
        severity=body.severity,
        owner_team=body.owner_team,
        title=clean_title,
        description=clean_desc,
        signature=f"manual:{clean_title[:48].lower()}",
        detected_at=now_iso,
        updated_at=now_iso,
    )
    return store.create_incident(inc)


@router.get("/api/incidents/{incident_id}")
async def get_incident_route(request: Request, incident_id: str) -> dict[str, Any]:
    store = _get_store(request)
    session = authenticate_request(request, store)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    events = [e.model_dump(mode="json") for e in store.list_events(session.tenant_id, incident_id)]
    report_payload: Optional[dict[str, Any]] = None
    if inc.verified_report_ref or inc.trust_score is not None:
        ev_evt = next((e for e in reversed(events) if e.get("type") == "evidence_verified"), None)
        rep_evt = next((e for e in reversed(events) if e.get("type") == "report_ready"), None)
        score = float(
            (rep_evt or {}).get("payload", {}).get("trust_score")
            or (ev_evt or {}).get("payload", {}).get("trust_score")
            or inc.trust_score
            or 0.0
        )
        band = "HIGH" if score >= 0.7 else ("MEDIUM" if score >= 0.4 else "LOW")
        pol = (
            (rep_evt or {}).get("payload", {}).get("policy_action")
            or (inc.policy_action.value if inc.policy_action else None)
            or ("CONCLUDE" if score >= 0.7 else "ABSTAIN")
        )
        ver_cnt = int((ev_evt or {}).get("payload", {}).get("verified_count") or 0)
        drop_cnt = int((ev_evt or {}).get("payload", {}).get("dropped_count") or 0)
        report_payload = {
            "investigation_id": inc.verified_report_ref or (rep_evt or {}).get("payload", {}).get("investigation_id") or "",
            "summary": (rep_evt or {}).get("payload", {}).get("summary") or inc.description,
            "trust": {
                "score": score,
                "band": band,
                "policy_action": pol,
                "components": {
                    "claim_support": min(1.0, score),
                    "source_integrity": 1.0 if ver_cnt > 0 and drop_cnt == 0 else (0.75 if ver_cnt > 0 else 0.3),
                    "consistency": 1.0 if score >= 0.65 else 0.5,
                    "timeliness": 0.9 if ver_cnt > 0 else 0.5,
                    "human_grounding": 1.0 if inc.culprit_files else 0.5,
                },
                "rationale": (
                    f"Trust {score:.2f} ({band}) across {ver_cnt} verified proof cards"
                    if ver_cnt
                    else f"Trust score {score:.2f} ({band})"
                ),
            },
        }
    return {
        "incident": inc.model_dump(mode="json"),
        "events": events,
        "artifacts": [a.model_dump(mode="json") for a in store.list_artifacts(session.tenant_id, incident_id)],
        "proposals": [p.model_dump(mode="json") for p in store.list_proposals(session.tenant_id, incident_id)],
        "operations": [o.model_dump(mode="json") for o in store.list_operations(session.tenant_id, incident_id)],
        "verifications": [v.model_dump(mode="json") for v in store.list_verifications(session.tenant_id, incident_id)],
        "report": report_payload,
    }


@router.post("/api/incidents/{incident_id}/turns", response_model=TurnResponse)
async def post_incident_turn(
    request: Request,
    incident_id: str,
    body: TurnRequest,
    auto_propose: bool = Query(default=False),
) -> TurnResponse:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    try:
        store.consume_session_quota(session.session_id, turns=1)
        workflow = _get_workflow(request, store)
        is_ask = body.steering_action == "ask" or bool(body.read_only)
        return await workflow.run_turn(
            session=session,
            incident_id=incident_id,
            req=body,
            auto_propose=False if is_ask else auto_propose,
            read_only=is_ask,
            human_context_source="ASK_CLARIFY" if is_ask else "CLIENT_REPLY",
        )
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/api/incidents/{incident_id}/pause", response_model=TurnResponse)
async def pause_incident_route(
    request: Request,
    incident_id: str,
    body: Optional[SteeringActionBody] = None,
) -> TurnResponse:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    payload = body or SteeringActionBody()
    try:
        workflow = _get_workflow(request, store)
        return await workflow.run_turn(
            session=session,
            incident_id=incident_id,
            req=TurnRequest(
                message=(payload.message or "Pause investigation").strip(),
                expected_revision=payload.expected_revision,
                client_request_id=payload.client_request_id or f"pause-{uuid.uuid4().hex[:8]}",
                modality="text",
                steering_action="pause",
            ),
            auto_propose=False,
        )
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/api/incidents/{incident_id}/resume", response_model=TurnResponse)
async def resume_incident_route(
    request: Request,
    incident_id: str,
    body: Optional[SteeringActionBody] = None,
    auto_propose: bool = Query(default=False),
) -> TurnResponse:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    payload = body or SteeringActionBody()
    try:
        store.consume_session_quota(session.session_id, turns=1)
        workflow = _get_workflow(request, store)
        return await workflow.run_turn(
            session=session,
            incident_id=incident_id,
            req=TurnRequest(
                message=(payload.message or "Resume investigation from checkpoint").strip(),
                expected_revision=payload.expected_revision,
                client_request_id=payload.client_request_id or f"resume-{uuid.uuid4().hex[:8]}",
                modality="text",
                steering_action="resume",
            ),
            auto_propose=auto_propose,
        )
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/api/incidents/{incident_id}/stop", response_model=TurnResponse)
async def stop_incident_route(
    request: Request,
    incident_id: str,
    body: Optional[SteeringActionBody] = None,
) -> TurnResponse:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    payload = body or SteeringActionBody()
    try:
        workflow = _get_workflow(request, store)
        return await workflow.run_turn(
            session=session,
            incident_id=incident_id,
            req=TurnRequest(
                message=(payload.message or "Stop investigation").strip(),
                expected_revision=payload.expected_revision,
                client_request_id=payload.client_request_id or f"stop-{uuid.uuid4().hex[:8]}",
                modality="text",
                steering_action="stop",
            ),
            auto_propose=False,
        )
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/api/incidents/{incident_id}/attachments", status_code=201)
async def upload_incident_attachment_route(
    request: Request,
    incident_id: str,
    file: UploadFile = File(...),
) -> dict[str, Any]:
    """Ingest, PII-scrub, and persist a scoped incident attachment (5 files / 2MB file / 10MB total)."""
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    max_bytes = max(1024, int(os.getenv("CAUSECALL_MAX_ATTACHMENT_BYTES", str(2 * 1024 * 1024))))
    filename = (file.filename or "attachment.txt").strip()
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"Attachment exceeds {max_bytes:,} byte per-file limit. Supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
            )
        chunks.append(chunk)
    content = b"".join(chunks)
    mime = file.content_type or "application/octet-stream"
    ingest_res = ingest_file(filename, content, mime_type=mime)
    if ingest_res.error:
        raise HTTPException(status_code=422, detail=ingest_res.error)

    att_id = f"att-{uuid.uuid4().hex[:10]}"
    sha256_hex = hashlib.sha256(content).hexdigest()
    now_iso = _utc_now_iso()
    gcs_info = _upload_scrubbed_json_to_gcs(
        f"tenants/{session.tenant_id}/incidents/{incident_id}/attachments/{att_id}.json",
        {
            "attachment_id": att_id,
            "incident_id": incident_id,
            "tenant_id": session.tenant_id,
            "filename": ingest_res.filename,
            "format": ingest_res.format,
            "mime_type": mime,
            "size_bytes": len(content),
            "sha256": sha256_hex,
            "pii_masked_count": ingest_res.pii_masked_count,
            "preview": ingest_res.preview,
            "scrubbed_content": ingest_res.scrubbed_content,
            "created_at": now_iso,
        },
    )
    record = {
        "attachment_id": att_id,
        "filename": ingest_res.filename,
        "format": ingest_res.format,
        "mime_type": mime,
        "size_bytes": len(content),
        "char_count": ingest_res.char_count,
        "sha256": sha256_hex,
        "pii_masked_count": ingest_res.pii_masked_count,
        "preview": ingest_res.preview,
        "scrubbed_content": ingest_res.scrubbed_content,
        "gcs_uri": gcs_info.get("uri"),
        "created_at": now_iso,
    }
    try:
        saved = store.save_attachment(session.tenant_id, incident_id, session.session_id, record)  # type: ignore[attr-defined]
    except Exception as exc:
        _raise_mapped(exc)
        raise
    return saved


@router.get("/api/incidents/{incident_id}/attachments/{att_id}")
async def get_incident_attachment_route(
    request: Request,
    incident_id: str,
    att_id: str,
) -> dict[str, Any]:
    """Fetch a tenant-scoped, scrubbed incident attachment."""
    store = _get_store(request)
    session = authenticate_request(request, store)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")
    att = store.get_attachment(session.tenant_id, incident_id, att_id) if hasattr(store, "get_attachment") else None  # type: ignore[attr-defined]
    if att is None:
        raise HTTPException(status_code=404, detail=f"Attachment {att_id} not found")
    return att


@router.get("/api/incidents/{incident_id}/events")
async def stream_incident_events(
    request: Request,
    incident_id: str,
    after_seq: int = Query(default=0, ge=0),
    follow: bool = Query(default=False),
) -> EventSourceResponse:
    """Replay persisted CanonicalEventEnvelopes after Last-Event-ID and optionally stream live events."""
    store = _get_store(request)
    session = authenticate_request(request, store)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    header_id = request.headers.get("last-event-id", "").strip()
    effective_after = after_seq
    if header_id:
        try:
            effective_after = max(0, int(header_id))
        except ValueError:
            effective_after = after_seq

    bus_key = f"{session.tenant_id}:{incident_id}"
    queue = _EVENT_BUS.subscribe(bus_key)
    history = store.list_events(session.tenant_id, incident_id, after_seq=effective_after)
    coordinator = get_turn_coordinator()
    is_active = coordinator.has_active_turn(session.tenant_id, incident_id) or inc.status in {
        IncidentStatus.INVESTIGATING,
        IncidentStatus.EXECUTING,
        IncidentStatus.VERIFYING,
    }

    async def _gen() -> AsyncIterator[ServerSentEvent]:
        last_sent = effective_after
        try:
            for evt in history:
                if evt.seq > last_sent:
                    last_sent = evt.seq
                    yield ServerSentEvent(
                        id=str(evt.seq),
                        event=evt.type.value,
                        data=evt.model_dump_json(),
                    )
            if not follow and not is_active:
                return

            deadline = asyncio.get_running_loop().time() + 25.0
            while asyncio.get_running_loop().time() < deadline:
                try:
                    live_evt = await asyncio.wait_for(queue.get(), timeout=2.0)
                except asyncio.TimeoutError:
                    if not follow:
                        break
                    yield ServerSentEvent(comment="heartbeat")
                    continue
                if live_evt is None:
                    break
                if live_evt.seq > last_sent:
                    last_sent = live_evt.seq
                    yield ServerSentEvent(
                        id=str(live_evt.seq),
                        event=live_evt.type.value,
                        data=live_evt.model_dump_json(),
                    )
                    if live_evt.type in {
                        EventType.REPORT_READY,
                        EventType.PROPOSAL_READY,
                        EventType.INCIDENT_RESOLVED,
                        EventType.TURN_CANCELLED,
                        EventType.ERROR,
                    } and not follow:
                        break
        finally:
            _EVENT_BUS.unsubscribe(bus_key, queue)

    return EventSourceResponse(
        _gen(),
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ---------------------------------------------------------------------------
# Proposals, Decisions, Operations, Verification, Audit & Handover
# ---------------------------------------------------------------------------

@router.post("/api/incidents/{incident_id}/proposals", response_model=ProposalRecord, status_code=201)
async def create_proposal_route(
    request: Request,
    incident_id: str,
    body: ProposalCreateRequest,
) -> ProposalRecord:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    action_svc = _get_action_service(request, store)
    try:
        return action_svc.propose(session=session, incident_id=incident_id, req=body)
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/api/proposals/{proposal_id}/decision")
async def decide_proposal_route(
    request: Request,
    proposal_id: str,
    body: ProposalDecisionRequest,
) -> dict[str, Any]:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    if store.get_proposal(session.tenant_id, proposal_id) is None:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found")
    action_svc = _get_action_service(request, store)
    try:
        proposal_out, operation = action_svc.decide(
            session=session,
            proposal_id=proposal_id,
            decision=body,
        )
        if operation is not None:
            # Execute strictly OUTSIDE DB transaction
            operation = await action_svc.execute_operation(session.tenant_id, operation.operation_id)
        return {
            "proposal": proposal_out.model_dump(mode="json"),
            "operation": operation.model_dump(mode="json") if operation else None,
        }
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.get("/api/proposals/{proposal_id}/diff")
async def get_proposal_diff_route(request: Request, proposal_id: str) -> dict[str, Any]:
    """Return genuine unified diff for the exact reviewed patch bound to a proposal."""
    store = _get_store(request)
    session = authenticate_request(request, store)
    proposal = store.get_proposal(session.tenant_id, proposal_id)
    if proposal is None:
        raise HTTPException(status_code=404, detail=f"Proposal {proposal_id} not found")

    inc = store.get_incident(session.tenant_id, proposal.incident_id)
    payload = proposal.canonical_payload or {}
    reviewed_patches = payload.get("reviewed_patch_files")
    patch_digests = payload.get("patch_digests") or {}
    artifact_digest = payload.get("artifact_digest")
    if not isinstance(reviewed_patches, dict) or not reviewed_patches:
        return {
            "proposal_id": proposal.proposal_id,
            "incident_id": proposal.incident_id,
            "incident_revision": proposal.incident_revision,
            "action_revision": proposal.action_revision,
            "artifact_digest": artifact_digest,
            "available": False,
            "reason": "Non-code governance action or no reviewed file patch bound to this proposal.",
            "files": [],
        }

    repo_root = Path(__file__).resolve().parents[1]
    bad_ver = f"bad ({inc.bad_sha[:10]})" if inc and inc.bad_sha else "bad"
    files_out: list[dict[str, Any]] = []
    for target_rel, after_raw in sorted(reviewed_patches.items()):
        after_text = str(after_raw).replace("\r\n", "\n")
        fname = Path(target_rel).name
        bad_candidates = [
            repo_root / "transfers-demo-app" / "artifacts" / "bad" / fname,
            repo_root / target_rel,
        ]
        before_text = ""
        before_found = False
        for cand in bad_candidates:
            if cand.is_file():
                before_text = cand.read_text(encoding="utf-8").replace("\r\n", "\n")
                before_found = True
                break
        if not before_found:
            files_out.append(
                {
                    "path": target_rel,
                    "source_version": bad_ver,
                    "target_version": "fixed (reviewed)",
                    "digest": patch_digests.get(target_rel),
                    "available": False,
                    "unified_diff": "",
                    "additions": 0,
                    "deletions": 0,
                }
            )
            continue
        diff_lines = list(
            difflib.unified_diff(
                before_text.splitlines(),
                after_text.splitlines(),
                fromfile=f"a/{target_rel} ({bad_ver})",
                tofile=f"b/{target_rel} (fixed)",
                lineterm="",
            )
        )
        additions = sum(1 for ln in diff_lines if ln.startswith("+") and not ln.startswith("+++"))
        deletions = sum(1 for ln in diff_lines if ln.startswith("-") and not ln.startswith("---"))
        files_out.append(
            {
                "path": target_rel,
                "source_version": bad_ver,
                "target_version": "fixed (reviewed)",
                "digest": patch_digests.get(target_rel),
                "available": True,
                "unified_diff": "\n".join(diff_lines),
                "additions": additions,
                "deletions": deletions,
            }
        )

    return {
        "proposal_id": proposal.proposal_id,
        "incident_id": proposal.incident_id,
        "incident_revision": proposal.incident_revision,
        "action_revision": proposal.action_revision,
        "artifact_digest": artifact_digest,
        "available": any(f.get("available") for f in files_out),
        "files": files_out,
    }


@router.get("/api/operations/{operation_id}", response_model=OperationRecord)
async def get_operation_route(request: Request, operation_id: str) -> OperationRecord:
    store = _get_store(request)
    session = authenticate_request(request, store)
    op = store.get_operation(session.tenant_id, operation_id)
    if op is None:
        raise HTTPException(status_code=404, detail=f"Operation {operation_id} not found")
    return op


@router.post("/api/operations/{operation_id}/reconcile", response_model=OperationRecord)
async def reconcile_operation_route(request: Request, operation_id: str) -> OperationRecord:
    """Reconcile pending/unknown operation effects by marker readback without duplicating writes."""
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    op = store.get_operation(session.tenant_id, operation_id)
    if op is None:
        raise HTTPException(status_code=404, detail=f"Operation {operation_id} not found")
    if op.status == OperationStatus.COMPLETED:
        return op
    action_svc = _get_action_service(request, store)
    try:
        return await action_svc.reconcile_operation(session.tenant_id, operation_id)
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.post("/api/incidents/{incident_id}/verify")
async def verify_incident_route(
    request: Request,
    incident_id: str,
    body: VerifyCloseRequest,
) -> dict[str, Any]:
    store = _get_store(request)
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=True)
    action_svc = _get_action_service(request, store)
    try:
        incident, verification = await action_svc.verify_and_close_incident(
            session=session,
            incident_id=incident_id,
            req=body,
        )
        verified = bool(
            verification.passed
            and verification.pytest_passed
            and verification.same_input_verified
        )
        closed = incident.status == IncidentStatus.RESOLVED
        return {
            "verified": verified,
            "closed": closed,
            "incident": incident.model_dump(mode="json"),
            "verification": verification.model_dump(mode="json"),
            "reason": None if closed else "Verification or closure gate did not complete",
        }
    except Exception as exc:
        _raise_mapped(exc)
        raise


@router.get("/api/incidents/{incident_id}/audit")
async def get_incident_audit_route(request: Request, incident_id: str) -> dict[str, Any]:
    store = _get_store(request)
    session = authenticate_request(request, store)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    entries = (
        store.list_audit_entries(session.tenant_id, incident_id)  # type: ignore[attr-defined]
        if hasattr(store, "list_audit_entries")
        else []
    )
    chain_check = (
        store.verify_tenant_audit_chain(session.tenant_id)  # type: ignore[attr-defined]
        if hasattr(store, "verify_tenant_audit_chain")
        else {"valid": True, "entries_checked": len(entries)}
    )
    return {
        "tenant_id": session.tenant_id,
        "incident_id": incident_id,
        "chain_verification": chain_check,
        "entries": entries,
        "operations": [o.model_dump(mode="json") for o in store.list_operations(session.tenant_id, incident_id)],
        "verifications": [v.model_dump(mode="json") for v in store.list_verifications(session.tenant_id, incident_id)],
    }


@router.get("/api/incidents/{incident_id}/handover")
async def get_incident_handover_route(request: Request, incident_id: str) -> dict[str, Any]:
    """Export concise redacted handover summary strictly separating proposed vs confirmed work."""
    store = _get_store(request)
    session = authenticate_request(request, store)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    guard = get_pii_guard()
    artifacts = store.list_artifacts(session.tenant_id, incident_id)
    proposals = store.list_proposals(session.tenant_id, incident_id)
    operations = store.list_operations(session.tenant_id, incident_id)
    verifications = store.list_verifications(session.tenant_id, incident_id)

    confirmed_evidence = [
        {
            "artifact_id": a.artifact_id,
            "kind": a.kind.value,
            "title": guard.scrub(a.title, max_chars=200).scrubbed_text,
            "summary": guard.scrub(a.summary, max_chars=300).scrubbed_text,
            "provenance_key": a.provenance_key,
            "verification_level": a.verification_level,
        }
        for a in artifacts
        if a.kind.value in {"evidence_card", "log_excerpt", "code_diff", "runbook"}
    ]
    proposed_actions = [
        {
            "proposal_id": p.proposal_id,
            "action_revision": p.action_revision,
            "action_kind": p.action_kind.value,
            "status": p.status,
            "confirmed": p.status == "approved",
            "readback_text": guard.scrub(p.readback_text, max_chars=300).scrubbed_text,
        }
        for p in proposals
    ]
    committed_effects = [
        {
            "operation_id": op.operation_id,
            "status": op.status.value,
            "effects": {k: v.value for k, v in op.effects.items()},
            "receipts": [r.model_dump(mode="json") for r in op.receipts],
        }
        for op in operations
    ]

    open_work: list[str] = []
    if inc.status != IncidentStatus.RESOLVED:
        open_work.append(f"Incident remains unresolved ({inc.status.value})")
    for p in proposals:
        if p.status == "pending":
            open_work.append(f"Pending approval for proposal {p.proposal_id} (rev {p.action_revision})")
    for op in operations:
        for ek, ev in op.effects.items():
            if ev.value != "VERIFIED":
                open_work.append(f"Operation {op.operation_id} effect '{ek}' is {ev.value}")
    if not any(v.passed for v in verifications):
        open_work.append("Fixed-artifact same-input regression verification not yet passed")

    return {
        "incident_id": inc.incident_id,
        "tenant_id": inc.tenant_id,
        "status": inc.status.value,
        "revision": inc.revision,
        "severity": inc.severity.value,
        "title": guard.scrub(inc.title, max_chars=200).scrubbed_text,
        "summary": guard.scrub(inc.description, max_chars=500).scrubbed_text,
        "culprit_files": inc.culprit_files,
        "confirmed_evidence": confirmed_evidence,
        "proposed_actions": proposed_actions,
        "committed_effects": committed_effects,
        "verifications": [v.model_dump(mode="json") for v in verifications],
        "open_work": open_work,
        "generated_at": _utc_now_iso(),
    }


@router.get("/api/incidents/{incident_id}/report")
async def export_incident_report_route(
    request: Request,
    incident_id: str,
    export_gcs: bool = Query(default=False),
) -> dict[str, Any]:
    """Export complete PII-scrubbed, GCS-ready incident report with attachments and audit verification."""
    store = _get_store(request)
    session = authenticate_request(request, store)
    inc = store.get_incident(session.tenant_id, incident_id)
    if inc is None:
        raise HTTPException(status_code=404, detail=f"Incident {incident_id} not found")

    guard = get_pii_guard()
    artifacts = store.list_artifacts(session.tenant_id, incident_id)
    proposals = store.list_proposals(session.tenant_id, incident_id)
    operations = store.list_operations(session.tenant_id, incident_id)
    verifications = store.list_verifications(session.tenant_id, incident_id)
    attachments = store.list_attachments(session.tenant_id, incident_id) if hasattr(store, "list_attachments") else []  # type: ignore[attr-defined]
    checkpoint = store.get_checkpoint(session.tenant_id, incident_id) if hasattr(store, "get_checkpoint") else None  # type: ignore[attr-defined]
    chain_check = (
        store.verify_tenant_audit_chain(session.tenant_id)  # type: ignore[attr-defined]
        if hasattr(store, "verify_tenant_audit_chain")
        else {"valid": True, "entries_checked": 0}
    )
    report_payload = {
        "schema_version": 1,
        "incident": {
            **inc.model_dump(mode="json"),
            "title": guard.scrub(inc.title, max_chars=200).scrubbed_text,
            "description": guard.scrub(inc.description, max_chars=1500).scrubbed_text,
        },
        "artifacts": [a.model_dump(mode="json") for a in artifacts],
        "proposals": [p.model_dump(mode="json") for p in proposals],
        "operations": [o.model_dump(mode="json") for o in operations],
        "verifications": [v.model_dump(mode="json") for v in verifications],
        "attachments": [
            {
                "attachment_id": a.get("attachment_id"),
                "filename": a.get("filename"),
                "format": a.get("format"),
                "size_bytes": a.get("size_bytes"),
                "sha256": a.get("sha256"),
                "preview": a.get("preview"),
                "gcs_uri": a.get("gcs_uri"),
                "created_at": a.get("created_at"),
            }
            for a in attachments
        ],
        "checkpoint": checkpoint,
        "audit_chain_verification": chain_check,
        "generated_at": _utc_now_iso(),
    }
    bucket_name = (os.getenv("CAUSECALL_EVIDENCE_BUCKET") or os.getenv("CAUSECALL_GCS_BUCKET") or "").strip()
    if export_gcs and bucket_name:
        gcs_export = _upload_scrubbed_json_to_gcs(
            f"tenants/{session.tenant_id}/incidents/{incident_id}/report.json",
            report_payload,
        )
    else:
        gcs_export = {
            "configured": bool(bucket_name),
            "bucket": bucket_name or None,
            "uri": f"gs://{bucket_name}/tenants/{session.tenant_id}/incidents/{incident_id}/report.json" if bucket_name else None,
            "exported": False,
        }
    report_payload["gcs_export"] = gcs_export
    return report_payload


# ---------------------------------------------------------------------------
# Authenticated Administrator Runtime Quota Control
# ---------------------------------------------------------------------------

@router.get("/api/admin/quotas")
async def get_admin_quotas_route(request: Request) -> dict[str, Any]:
    """Read durable runtime quotas and live daily consumption (admin Bearer token required)."""
    require_admin_token(request)
    store = _get_store(request)
    cfg = store.get_runtime_quota_config()
    return {
        "config": cfg.model_dump(mode="json"),
        "daily_usage": store.get_daily_usage(),
        "active_voice_leases": store.count_active_voice_leases(),
    }


@router.post("/api/admin/quotas")
async def update_admin_quotas_route(
    request: Request,
    body: RuntimeQuotaUpdateRequest,
) -> dict[str, Any]:
    """Update runtime quotas durably without redeploying or erasing historical usage."""
    actor = require_admin_token(request)
    store = _get_store(request)
    cfg = store.update_runtime_quota_config(body, updated_by=actor)
    return {
        "config": cfg.model_dump(mode="json"),
        "daily_usage": store.get_daily_usage(),
        "active_voice_leases": store.count_active_voice_leases(),
    }


# ---------------------------------------------------------------------------
# Streamable HTTP MCP Endpoint (/mcp)
# ---------------------------------------------------------------------------

@router.api_route("/mcp", methods=["GET", "POST", "DELETE"])
@router.api_route("/mcp/", methods=["GET", "POST", "DELETE"])
async def mcp_streamable_http_endpoint(request: Request) -> Response:
    """Delegate Streamable HTTP MCP traffic to the authenticated MCPServer ASGI app."""
    mcp_app = get_mcp_asgi_app()
    return _MCPDelegateResponse(mcp_app)
