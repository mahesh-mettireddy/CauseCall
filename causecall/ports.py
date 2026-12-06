"""Frozen abstract port interfaces for CauseCall durable state, sandbox, and voice."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Optional

from causecall.contracts import (
    CanonicalEventEnvelope,
    DemoSessionInfo,
    IncidentRecord,
    OperationRecord,
    ProposalDecisionRequest,
    ProposalRecord,
    RuntimeQuotaConfig,
    RuntimeQuotaUpdateRequest,
    SandboxRegressionRequest,
    SandboxRegressionResult,
    SandboxTransactionResult,
    SandboxTransferRequest,
    TypedArtifact,
)


class StateStore(ABC):
    """Durable transactional store (SQLite locally, Firestore in hosted Cloud Run)."""

    @property
    @abstractmethod
    def backend_name(self) -> str: ...

    @property
    @abstractmethod
    def ready(self) -> bool: ...

    @abstractmethod
    def create_session(self, session: DemoSessionInfo) -> DemoSessionInfo: ...

    @abstractmethod
    def get_session(self, session_id: str) -> Optional[DemoSessionInfo]: ...

    @abstractmethod
    def consume_session_quota(
        self,
        session_id: str,
        *,
        turns: int = 0,
        voice_seconds: int = 0,
        tool_calls: int = 0,
        argon_calls: int = 0,
        reasoning_calls: int = 0,
        for_verification: bool = False,
    ) -> DemoSessionInfo: ...

    def get_runtime_quota_config(self) -> RuntimeQuotaConfig:
        return RuntimeQuotaConfig.from_env()

    def update_runtime_quota_config(
        self,
        update: RuntimeQuotaUpdateRequest,
        *,
        updated_by: str = "admin",
    ) -> RuntimeQuotaConfig:
        raise NotImplementedError("Runtime quota configuration update is not supported on this store")

    def get_daily_usage(self, day_utc: Optional[str] = None) -> dict[str, Any]:
        return {"day_utc": day_utc or "", "session_count": 0, "voice_seconds_used": 0}

    def acquire_voice_lease(self, session_id: str, *, tenant_id: str = "", ttl_seconds: int = 30) -> dict[str, Any]:
        return {"session_id": session_id, "active_count": 1}

    def renew_voice_lease(self, session_id: str, *, ttl_seconds: int = 30) -> None:
        return None

    def release_voice_lease(self, session_id: str) -> None:
        return None

    def count_active_voice_leases(self) -> int:
        return 0

    @abstractmethod
    def create_incident(self, incident: IncidentRecord) -> IncidentRecord: ...

    @abstractmethod
    def get_incident(self, tenant_id: str, incident_id: str) -> Optional[IncidentRecord]: ...

    @abstractmethod
    def list_incidents(self, tenant_id: str, *, status: Optional[str] = None, limit: int = 50) -> list[IncidentRecord]: ...

    @abstractmethod
    def find_incident_by_trace_or_signature(self, tenant_id: str, trace_id: str, signature: str) -> Optional[IncidentRecord]: ...

    @abstractmethod
    def update_incident_cas(
        self,
        tenant_id: str,
        incident_id: str,
        expected_revision: int,
        updates: dict[str, Any],
    ) -> IncidentRecord: ...

    @abstractmethod
    def append_event(
        self,
        tenant_id: str,
        incident_id: str,
        event_type: str,
        revision: int,
        payload: dict[str, Any],
        turn_id: Optional[str] = None,
    ) -> CanonicalEventEnvelope: ...

    @abstractmethod
    def list_events(self, tenant_id: str, incident_id: str, *, after_seq: int = 0) -> list[CanonicalEventEnvelope]: ...

    @abstractmethod
    def save_artifacts(self, tenant_id: str, incident_id: str, artifacts: list[TypedArtifact]) -> None: ...

    @abstractmethod
    def list_artifacts(self, tenant_id: str, incident_id: str) -> list[TypedArtifact]: ...

    @abstractmethod
    def create_proposal(self, proposal: ProposalRecord) -> ProposalRecord: ...

    @abstractmethod
    def get_proposal(self, tenant_id: str, proposal_id: str) -> Optional[ProposalRecord]: ...

    @abstractmethod
    def list_proposals(self, tenant_id: str, incident_id: str) -> list[ProposalRecord]: ...

    @abstractmethod
    def supersede_pending_proposals(self, tenant_id: str, incident_id: str, reason: str, superseded_by: Optional[str] = None) -> int: ...

    @abstractmethod
    def process_proposal_decision_cas(
        self,
        *,
        tenant_id: str,
        actor_id: str,
        session_id: str,
        proposal_id: str,
        decision: ProposalDecisionRequest,
        now_iso: str,
    ) -> tuple[ProposalRecord, Optional[OperationRecord]]:
        """Atomically validate challenge/hash/expiry/revision and, on approve, reserve ONE OperationRecord."""

    @abstractmethod
    def get_operation(self, tenant_id: str, operation_id: str) -> Optional[OperationRecord]: ...

    @abstractmethod
    def list_operations(self, tenant_id: str, incident_id: str) -> list[OperationRecord]: ...

    @abstractmethod
    def update_operation(self, tenant_id: str, operation: OperationRecord) -> OperationRecord: ...

    @abstractmethod
    def save_verification(self, tenant_id: str, incident_id: str, verification: SandboxRegressionResult) -> None: ...

    @abstractmethod
    def list_verifications(self, tenant_id: str, incident_id: str) -> list[SandboxRegressionResult]: ...


class SandboxClient(ABC):
    """HTTP client communicating with isolated transfers-demo-app service."""

    @abstractmethod
    async def health(self) -> dict[str, Any]: ...

    @abstractmethod
    async def execute_transaction(self, req: SandboxTransferRequest) -> SandboxTransactionResult: ...

    @abstractmethod
    async def query_logs(self, *, trace_id: Optional[str] = None, limit: int = 50) -> list[dict[str, Any]]: ...

    @abstractmethod
    async def get_transaction(self, transfer_id: str) -> Optional[dict[str, Any]]: ...

    @abstractmethod
    async def get_revision(self, artifact_id: str = "bad") -> dict[str, Any]: ...

    @abstractmethod
    async def run_regression(self, req: SandboxRegressionRequest) -> SandboxRegressionResult: ...

    @abstractmethod
    async def stage_artifact(self, artifact_id: str, operation_id: str) -> dict[str, Any]: ...
