"""Pydantic Data Models for Transfers Microservice."""

from __future__ import annotations

from enum import Enum
from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


class TransferStatus(str, Enum):
    INITIATED = "INITIATED"
    PROCESSING = "PROCESSING"
    COMPLETED = "COMPLETED"
    REJECTED_CUTOFF = "REJECTED_CUTOFF"
    REJECTED_LIMIT = "REJECTED_LIMIT"
    REJECTED_DUPLICATE = "REJECTED_DUPLICATE"
    FAILED = "FAILED"
    PENDING_SETTLEMENT = "PENDING_SETTLEMENT"


class TransferType(str, Enum):
    IMPS = "IMPS"
    NEFT = "NEFT"
    RTGS = "RTGS"
    SAME_DAY = "SAME_DAY"


class TransferRequest(BaseModel):
    sender_account: str
    beneficiary_account: str
    beneficiary_ifsc: Optional[str] = None
    beneficiary_swift: Optional[str] = None
    amount: float = Field(..., gt=0)
    transfer_type: TransferType = TransferType.SAME_DAY
    currency: str = "INR"
    narrative: Optional[str] = None
    idempotency_key: Optional[str] = None


class TransferRecord(BaseModel):
    transfer_id: str
    sender_account: str
    beneficiary_account: str
    amount: float
    fee: float = 0.0
    status: TransferStatus
    transfer_type: TransferType
    created_at: str
    updated_at: str
    trace_id: str
    error_message: Optional[str] = None


class FeeCalculationRequest(BaseModel):
    amount: float
    tier: str = "standard"
    currency: str = "INR"


class FeeCalculationResponse(BaseModel):
    amount: float
    tier: str
    fee: float
    total_deduction: float


class LimitCheckRequest(BaseModel):
    account_number: str
    transfer_amount: float
    accumulated_today: float = 0.0


class LimitCheckResponse(BaseModel):
    account_number: str
    allowed: bool
    limit: float
    accumulated: float
    requested: float
    remaining: float


class SMSDispatchStatus(str, Enum):
    DELIVERED = "DELIVERED"
    FAILED = "FAILED"
    QUEUED = "QUEUED"


class SMSNotificationRequest(BaseModel):
    recipient_mobile: str
    message: str
    trace_id: str


class SettlementBatch(BaseModel):
    batch_id: str
    clearing_cycle: str
    status: str
    transfer_count: int
    total_amount: float
    scheduled_settlement: str


# ---------------------------------------------------------------------------
# Isolated Sandbox HTTP Contracts (mirrors causecall.contracts locally)
# ---------------------------------------------------------------------------

class SandboxTransferRequest(BaseModel):
    amount_minor: int = Field(..., gt=0, le=1_000_000_000)
    transfer_type: Literal["same_day", "standard", "neft", "rtgs"] = "same_day"
    tier: Literal["standard", "express"] = "standard"
    clock_case: Literal["early_morning_ist", "midday_ist", "after_cutoff_ist", "custom"] = "early_morning_ist"
    clock_override_utc: Optional[str] = Field(default=None, max_length=64)
    idempotency_key: Optional[str] = Field(default=None, max_length=128)
    sender_account: str = Field(default="123456789012", max_length=32)
    beneficiary_account: str = Field(default="987654321098", max_length=32)
    artifact_id: Optional[Literal["bad", "fixed"]] = None
    tenant_id: Optional[str] = Field(default=None, max_length=64)


class SandboxTransactionResult(BaseModel):
    ok: bool
    status: str
    http_status: int
    transfer_id: str
    trace_id: str
    amount_minor: int
    fee_minor: int = 0
    currency: str = "INR"
    transfer_type: str
    tier: str = "standard"
    artifact_id: str
    runtime_sha: str
    evaluated_clock_utc: str
    evaluated_clock_ist: str
    error_code: Optional[str] = None
    error_message: Optional[str] = None
    culprit_file: Optional[str] = None
    culprit_line: Optional[int] = None
    log_ids: list[str] = Field(default_factory=list)
    incident_id: Optional[str] = None
    deduplicated: bool = False


class SandboxRegressionRequest(BaseModel):
    incident_id: Optional[str] = None
    operation_id: Optional[str] = None
    artifact_id: Literal["bad", "fixed"] = "fixed"
    baseline_input: SandboxTransferRequest
    fresh_idempotency_key: str = Field(..., min_length=4, max_length=128)


class SandboxRegressionResult(BaseModel):
    passed: bool
    artifact_id: str
    runtime_sha: str
    pytest_passed: bool
    pytest_summary: str
    before_outcome: dict[str, Any]
    after_outcome: dict[str, Any]
    same_input_verified: bool
    trace_id: str
    ledger_record: dict[str, Any]
    verified_at: str


class ArtifactStageRequest(BaseModel):
    artifact_id: Literal["bad", "fixed"]
    operation_id: str = Field(..., min_length=1, max_length=128)
    tenant_id: Optional[str] = Field(default=None, max_length=64)
