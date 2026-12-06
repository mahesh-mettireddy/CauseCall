"""FastAPI Microservice Entrypoint for TransfersDemoApp."""

from __future__ import annotations

import hmac
from typing import Any, Optional

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from app.beneficiary.manager import add_international_beneficiary
from app.config import get_shared_secret, settings
import os
from app.fees.calculator import calculate_transfer_fee
from app.limits.daily_limit import DailyLimitExceededException, check_daily_limit
from app.models import (
    ArtifactStageRequest,
    FeeCalculationRequest,
    FeeCalculationResponse,
    LimitCheckRequest,
    LimitCheckResponse,
    SandboxRegressionRequest,
    SandboxRegressionResult,
    SandboxTransactionResult,
    SandboxTransferRequest,
    TransferRecord,
    TransferRequest,
)
from app.sandbox_store import (
    ArtifactNotStagedError,
    ClockConfigError,
    check_sandbox_backend_ready,
    execute_sandbox_transaction,
    get_active_artifact_id,
    get_revision_info,
    get_sandbox_transaction,
    query_sandbox_logs,
    run_sandbox_regression,
    stage_artifact_in_store,
)
from app.settlement.batch import process_settlement_batch
from app.transfers.cutoff import CutoffExceededException
from app.transfers.idempotency import DuplicateRequestException
from app.transfers.service import get_transfer_by_id, process_transfer

app = FastAPI(
    title=settings.app_name,
    version=settings.version,
    description="Isolated Transfers Sandbox Microservice for CauseCall",
)


@app.get("/healthz")
def healthz(tenant_id: Optional[str] = Query(default=None)) -> dict[str, Any]:
    """Liveness/readiness probe with backend status."""
    backend, backend_ready, backend_err = check_sandbox_backend_ready()
    try:
        active_id = get_active_artifact_id(tenant_id=tenant_id)
        rev = get_revision_info(active_id, tenant_id=tenant_id)
        runtime_sha = rev["runtime_sha"]
    except Exception:
        active_id = "unknown"
        runtime_sha = ""
    return {
        "status": "ok" if backend_ready else "not_ready",
        "service": settings.app_name,
        "git_sha": os.environ.get("CAUSECALL_GIT_SHA", "dev"),
        "state_backend": backend,
        "state_backend_ready": backend_ready,
        "state_backend_error": backend_err,
        "active_artifact_id": active_id,
        "runtime_sha": runtime_sha,
    }


@app.get("/health")
def health(tenant_id: Optional[str] = Query(default=None)) -> JSONResponse:
    """Detailed health endpoint checking configured SQLite/Firestore readiness without silent fallback."""
    backend, backend_ready, backend_err = check_sandbox_backend_ready()
    if not backend_ready:
        return JSONResponse(
            status_code=503,
            content={
                "status": "unhealthy",
                "service": settings.app_name,
                "version": settings.version,
                "state_backend": backend,
                "state_backend_ready": False,
                "state_backend_error": backend_err,
            },
        )
    active_id = get_active_artifact_id(tenant_id=tenant_id)
    rev = get_revision_info(active_id, tenant_id=tenant_id)
    return JSONResponse(
        status_code=200,
        content={
            "status": "healthy",
            "service": settings.app_name,
            "version": settings.version,
            "git_sha": os.environ.get("CAUSECALL_GIT_SHA", "dev"),
            "environment": settings.environment,
            "state_backend": backend,
            "state_backend_ready": True,
            "active_artifact_id": active_id,
            "runtime_sha": rev["runtime_sha"],
            "sqlite_ready": backend == "sqlite" and backend_ready,
            "firestore_ready": backend == "firestore" and backend_ready,
        },
    )


@app.get("/api/revision")
def read_revision(
    artifact_id: Optional[str] = Query(default=None),
    tenant_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """Return attested runtime SHA, file digests, and source contents for an artifact."""
    try:
        return get_revision_info(artifact_id, tenant_id=tenant_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/sandbox/transactions", response_model=SandboxTransactionResult)
async def create_sandbox_transaction(
    req: SandboxTransferRequest,
    request: Request,
) -> JSONResponse:
    """Execute a synthetic sandbox transaction against the staged artifact and clock case."""
    try:
        result = execute_sandbox_transaction(req, headers=dict(request.headers))
        return JSONResponse(status_code=result.http_status, content=result.model_dump())
    except ClockConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except ArtifactNotStagedError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.get("/api/sandbox/transactions/{transfer_id}")
def read_sandbox_transaction(
    transfer_id: str,
    tenant_id: Optional[str] = Query(default=None),
) -> dict[str, Any]:
    """Fetch a persisted synthetic transfer record from Firestore or SQLite (tenant-scoped when supplied)."""
    record = get_sandbox_transaction(transfer_id, tenant_id=tenant_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"Sandbox transfer {transfer_id} not found")
    return record


@app.get("/api/logs")
def read_logs(
    trace_id: Optional[str] = Query(default=None),
    level: Optional[str] = Query(default=None),
    tenant_id: Optional[str] = Query(default=None),
    limit: int = Query(default=50, ge=1, le=500),
) -> dict[str, Any]:
    """Query structured, PII-redacted JSONL runtime logs."""
    logs = query_sandbox_logs(trace_id=trace_id, level=level, tenant_id=tenant_id, limit=limit)
    active_id = get_active_artifact_id(tenant_id=tenant_id)
    rev = get_revision_info(active_id, tenant_id=tenant_id)
    return {
        "logs": logs,
        "count": len(logs),
        "active_artifact_id": active_id,
        "runtime_sha": rev["runtime_sha"],
    }


@app.post("/api/regression/run", response_model=SandboxRegressionResult)
def run_regression_endpoint(req: SandboxRegressionRequest) -> SandboxRegressionResult:
    """Run real pytest suite and before/after same-input verification."""
    try:
        return run_sandbox_regression(req)
    except ClockConfigError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class _ExtendedArtifactStageRequest(ArtifactStageRequest):
    staged_modules: Optional[list[str]] = None
    artifact_digest: Optional[str] = None


@app.post("/api/artifacts/stage")
def stage_artifact_endpoint(
    req: _ExtendedArtifactStageRequest,
    x_sandbox_secret: Optional[str] = Header(default=None, alias="X-Sandbox-Secret"),
) -> dict[str, Any]:
    """Persistently switch the active reviewed sandbox artifact."""
    expected_secret = get_shared_secret()
    sandbox_mode = os.getenv("SANDBOX_MODE", os.getenv("CAUSECALL_MODE", "local")).strip().lower()
    if not expected_secret and sandbox_mode != "local":
        raise HTTPException(status_code=503, detail="SANDBOX_SHARED_SECRET must be configured outside local mode")
    if expected_secret:
        if not x_sandbox_secret or not hmac.compare_digest(x_sandbox_secret, expected_secret):
            raise HTTPException(status_code=401, detail="Invalid or missing X-Sandbox-Secret")
    try:
        return stage_artifact_in_store(
            req.artifact_id,
            req.operation_id,
            tenant_id=req.tenant_id,
            staged_modules=req.staged_modules,
            artifact_digest=req.artifact_digest,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# ---------------------------------------------------------------------------
# Legacy TransfersDemoApp Endpoints (preserved for backward compatibility)
# ---------------------------------------------------------------------------

@app.post("/api/transfers", response_model=TransferRecord)
async def create_transfer(transfer_req: TransferRequest, request: Request) -> TransferRecord:
    """Submit a legacy fund transfer request."""
    try:
        headers_dict = dict(request.headers)
        record = process_transfer(transfer_req, headers=headers_dict)
        return record
    except CutoffExceededException as ce:
        raise HTTPException(status_code=400, detail=str(ce)) from ce
    except DailyLimitExceededException as de:
        raise HTTPException(status_code=422, detail=str(de)) from de
    except DuplicateRequestException as dup:
        raise HTTPException(status_code=409, detail=str(dup)) from dup
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Internal transfer processing error: {str(e)}") from e


@app.get("/api/transfers/{transfer_id}", response_model=TransferRecord)
def read_transfer(transfer_id: str) -> TransferRecord:
    try:
        return get_transfer_by_id(transfer_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Transfer {transfer_id} not found") from exc


@app.post("/api/fees/calculate", response_model=FeeCalculationResponse)
def calculate_fee_endpoint(req: FeeCalculationRequest) -> FeeCalculationResponse:
    fee = calculate_transfer_fee(req.amount, req.tier)
    return FeeCalculationResponse(
        amount=req.amount,
        tier=req.tier,
        fee=fee,
        total_deduction=round(req.amount + fee, 2),
    )


@app.post("/api/limits/check", response_model=LimitCheckResponse)
def check_limit_endpoint(req: LimitCheckRequest) -> LimitCheckResponse:
    try:
        check_daily_limit(req.transfer_amount, req.accumulated_today)
        return LimitCheckResponse(
            account_number=req.account_number,
            allowed=True,
            limit=settings.daily_transfer_limit,
            accumulated=req.accumulated_today,
            requested=req.transfer_amount,
            remaining=max(0.0, settings.daily_transfer_limit - (req.accumulated_today + req.transfer_amount)),
        )
    except DailyLimitExceededException:
        return LimitCheckResponse(
            account_number=req.account_number,
            allowed=False,
            limit=settings.daily_transfer_limit,
            accumulated=req.accumulated_today,
            requested=req.transfer_amount,
            remaining=max(0.0, settings.daily_transfer_limit - req.accumulated_today),
        )


@app.post("/api/settlement/batch/{batch_id}")
def run_batch_settlement(batch_id: str, scheduled_date: Optional[str] = None) -> dict[str, str]:
    return process_settlement_batch(batch_id, scheduled_date)


@app.post("/api/beneficiaries/international")
def register_international_beneficiary(payload: dict[str, Any]) -> dict[str, Any]:
    return add_international_beneficiary(
        iban_or_account=payload.get("iban_or_account", ""),
        swift_bic=payload.get("swift_bic", ""),
        country=payload.get("country", ""),
        name=payload.get("name", ""),
        purpose_code=payload.get("purpose_code", "S0102"),
    )
