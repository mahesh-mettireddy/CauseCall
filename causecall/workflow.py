"""Thin LangGraph StateGraph workflow controller wrapping InvestigationManager."""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from typing import Any, Callable, Optional, TypedDict

from langgraph.graph import END, START, StateGraph

from causecall.action_service import ActionService
from causecall.contracts import (
    ActionKind,
    ArtifactKind,
    DemoSessionInfo,
    EventType,
    IncidentRecord,
    IncidentStatus,
    ProposalCreateRequest,
    TurnRequest,
    TurnResponse,
    TypedArtifact,
)
from causecall.knowledge import search_knowledge
from causecall.ports import SandboxClient, StateStore
from causecall.store import StoreConflictError, StoreNotFoundError
from engine.orchestrator import get_manager
from engine.pii_guard import get_pii_guard
from engine.schemas import (
    HumanContext,
    InvestigationCreateRequest,
    PolicyAction,
    ReportOutput,
    Severity,
    SourceType,
)

logger = logging.getLogger("causecall.workflow")

_CONTRADICTION_HINTS = (
    "contradict",
    "correction",
    "corrected",
    "new evidence",
    "actually",
    "instead",
    "not cutoff",
    "not fee",
    "wrong root cause",
    "reopen",
    "supersede",
    "updated record",
    "false premise",
)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class TurnCoordinator:
    """Thread-safe per-incident turn revision tracker for barge-in cancellation."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._latest_rev: dict[str, int] = {}
        self._cancelled: set[tuple[str, int]] = set()
        self._active_tasks: dict[str, set[int]] = {}

    @staticmethod
    def _key(tenant_id: str, incident_id: str) -> str:
        return f"{tenant_id}:{incident_id}"

    def begin_turn(self, tenant_id: str, incident_id: str) -> int:
        key = self._key(tenant_id, incident_id)
        with self._lock:
            prev = self._latest_rev.get(key, 0)
            if prev > 0:
                self._cancelled.add((key, prev))
            nxt = prev + 1
            self._latest_rev[key] = nxt
            self._active_tasks.setdefault(key, set()).add(nxt)
            return nxt

    def finish_turn(self, tenant_id: str, incident_id: str, turn_revision: int) -> None:
        key = self._key(tenant_id, incident_id)
        with self._lock:
            active = self._active_tasks.get(key)
            if active:
                active.discard(turn_revision)

    def cancel_turn(self, tenant_id: str, incident_id: str, turn_revision: Optional[int] = None) -> int:
        key = self._key(tenant_id, incident_id)
        with self._lock:
            target = turn_revision if turn_revision is not None else self._latest_rev.get(key, 0)
            if target > 0:
                self._cancelled.add((key, target))
            return target

    def is_cancelled(self, tenant_id: str, incident_id: str, turn_revision: int) -> bool:
        key = self._key(tenant_id, incident_id)
        with self._lock:
            if (key, turn_revision) in self._cancelled:
                return True
            return self._latest_rev.get(key, 0) > turn_revision

    def has_active_turn(self, tenant_id: str, incident_id: str) -> bool:
        key = self._key(tenant_id, incident_id)
        with self._lock:
            return bool(self._active_tasks.get(key))


_default_coordinator = TurnCoordinator()


def get_turn_coordinator() -> TurnCoordinator:
    return _default_coordinator


class WorkflowState(TypedDict, total=False):
    tenant_id: str
    actor_id: str
    session_id: str
    session: DemoSessionInfo
    incident_id: str
    turn_id: str
    turn_revision: int
    clean_message: str
    selected_artifact_id: Optional[str]
    expected_revision: Optional[int]
    modality: str
    auto_propose: bool
    read_only: bool
    human_context_source: str
    is_contradiction_turn: bool
    cancelled: bool
    abstention_reason: Optional[str]
    incident: IncidentRecord
    scoped_context: dict[str, Any]
    report: ReportOutput
    artifacts: list[TypedArtifact]
    proposal_id: Optional[str]
    assistant_message: str
    error: Optional[str]


def _resolve_sandbox_client() -> Optional[SandboxClient]:
    try:
        mod = importlib.import_module("causecall.integrations.sandbox_client")
        factory = getattr(mod, "get_sandbox_client", None)
        if callable(factory):
            return factory()
        cls = getattr(mod, "HttpSandboxClient", None)
        if cls is not None:
            return cls()
    except ImportError:
        return None
    except Exception:
        return None
    return None


def _looks_like_contradiction_or_update(
    message: str,
    incident: IncidentRecord,
    human_context_source: str,
) -> bool:
    if human_context_source == "EVIDENCE_UPDATE":
        return True
    prior_exists = bool(incident.verified_report_ref) or incident.status in {
        IncidentStatus.ROOT_CAUSE_VERIFIED,
        IncidentStatus.ACTION_PROPOSED,
        IncidentStatus.AWAITING_APPROVAL,
        IncidentStatus.REMEDIATION_STAGED,
        IncidentStatus.RESOLVED,
    }
    if not prior_exists:
        return False
    low = message.lower()
    if any(hint in low for hint in _CONTRADICTION_HINTS):
        return True
    # Also detect if message shifts culprit module away from currently verified culprits
    if incident.culprit_files:
        mentioned_modules = re.findall(r"app/[a-zA-Z0-9_/]+\.py", low)
        if mentioned_modules and not any(m in incident.culprit_files for m in mentioned_modules):
            return True
    return False


def _choose_scenario_id(clean_message: str, selected_artifact_id: Optional[str], incident: IncidentRecord) -> str:
    if selected_artifact_id and re.fullmatch(r"S\d{2}", selected_artifact_id.strip()):
        return selected_artifact_id.strip()
    match = re.search(r"\b(S(?:0[1-9]|1[0-1]))\b", clean_message)
    if match:
        return match.group(1)
    if incident.last_transaction:
        return "CUSTOM"
    return "CUSTOM"


def _report_to_typed_artifacts(report: ReportOutput, revision: int, now_iso: str) -> list[TypedArtifact]:
    guard = get_pii_guard()
    artifacts: list[TypedArtifact] = []
    for card in report.verified_cards:
        if card.source_type == SourceType.LOG:
            kind = ArtifactKind.LOG_EXCERPT
        elif card.source_type == SourceType.CODE:
            kind = ArtifactKind.CODE_DIFF
        elif card.source_type == SourceType.DOC:
            kind = ArtifactKind.RUNBOOK
        else:
            kind = ArtifactKind.EVIDENCE_CARD

        clean_snippet = guard.scrub(card.snippet, max_chars=400).scrubbed_text
        clean_claim = guard.scrub(card.claim, max_chars=240).scrubbed_text
        art_id = f"art-{report.investigation_id}-{card.card_id}".lower()
        artifacts.append(
            TypedArtifact(
                artifact_id=art_id,
                kind=kind,
                title=f"[{card.specialist}] {clean_claim[:90]}",
                summary=clean_snippet,
                data={
                    "card_id": card.card_id,
                    "specialist": card.specialist,
                    "source_type": card.source_type.value,
                    "pointer": card.pointer,
                    "stance": card.stance.value,
                    "observed_at": card.observed_at,
                    "github_permalink": card.github_permalink,
                },
                verification_level=card.verification.evidence_level.value,
                provenance_key=card.verification.provenance_key,
                revision=revision,
                created_at=now_iso,
            )
        )

    if report.withdrawn_conclusion is not None:
        artifacts.append(
            TypedArtifact(
                artifact_id=f"art-{report.investigation_id}-withdrawn",
                kind=ArtifactKind.TIMELINE,
                title=f"Withdrawn Conclusion (rev {report.withdrawn_conclusion.prior_report_revision})",
                summary=guard.scrub(report.withdrawn_conclusion.withdrawal_reason, max_chars=300).scrubbed_text,
                data=report.withdrawn_conclusion.model_dump(mode="json"),
                verification_level="SUPERSEDED",
                provenance_key=f"withdrawn:{report.withdrawn_conclusion.parent_investigation_id}",
                revision=revision,
                created_at=now_iso,
            )
        )

    return artifacts


class CauseCallWorkflow:
    """Thin LangGraph workflow coordinating InvestigationManager, StateStore, and ActionService."""

    def __init__(
        self,
        *,
        store: StateStore,
        action_service: Optional[ActionService] = None,
        sandbox_client: Optional[SandboxClient] = None,
        coordinator: Optional[TurnCoordinator] = None,
        event_publisher: Optional[Callable[[str, Any], None]] = None,
        investigation_runner: Optional[Callable[[InvestigationCreateRequest], Any]] = None,
    ) -> None:
        self._store = store
        self._action_service = action_service or ActionService(
            store=store,
            sandbox_client=sandbox_client,
            event_publisher=event_publisher,
        )
        self._sandbox_client = sandbox_client
        self._coordinator = coordinator or get_turn_coordinator()
        self._event_publisher = event_publisher
        self._investigation_runner = investigation_runner
        self._graph = self._compile_graph()

    def _emit(
        self,
        tenant_id: str,
        incident_id: str,
        event_type: EventType,
        revision: int,
        payload: dict[str, Any],
        turn_id: Optional[str] = None,
    ) -> None:
        env = self._store.append_event(
            tenant_id,
            incident_id,
            event_type.value,
            revision,
            payload,
            turn_id=turn_id,
        )
        if self._event_publisher is not None:
            try:
                self._event_publisher(f"{tenant_id}:{incident_id}", env)
            except Exception:
                pass

    def _audit(self, tenant_id: str, incident_id: str, step: str, payload: dict[str, Any]) -> None:
        if hasattr(self._store, "append_audit_entry"):
            self._store.append_audit_entry(tenant_id, incident_id, step, payload)  # type: ignore[attr-defined]

    def _is_cancelled(self, state: WorkflowState) -> bool:
        return self._coordinator.is_cancelled(
            state["tenant_id"], state["incident_id"], state["turn_revision"]
        )

    def _compile_graph(self) -> Any:
        graph = StateGraph(WorkflowState)
        graph.add_node("intake", self._node_intake)
        graph.add_node("scoped_context", self._node_scoped_context)
        graph.add_node("investigate", self._node_investigate)
        graph.add_node("verify", self._node_verify)
        graph.add_node("propose", self._node_propose)
        graph.add_node("await_decision", self._node_await_decision)
        graph.add_node("finalize", self._node_finalize)

        graph.add_edge(START, "intake")
        graph.add_conditional_edges(
            "intake",
            lambda s: "finalize" if s.get("cancelled") else "scoped_context",
            {"finalize": "finalize", "scoped_context": "scoped_context"},
        )
        graph.add_conditional_edges(
            "scoped_context",
            lambda s: "finalize" if s.get("cancelled") else "investigate",
            {"finalize": "finalize", "investigate": "investigate"},
        )
        graph.add_conditional_edges(
            "investigate",
            lambda s: "finalize" if s.get("cancelled") or s.get("error") else "verify",
            {"finalize": "finalize", "verify": "verify"},
        )
        graph.add_conditional_edges(
            "verify",
            self._route_after_verify,
            {"propose": "propose", "finalize": "finalize"},
        )
        graph.add_edge("propose", "await_decision")
        graph.add_edge("await_decision", "finalize")
        graph.add_edge("finalize", END)
        return graph.compile()

    def _route_after_verify(self, state: WorkflowState) -> str:
        if state.get("cancelled") or state.get("read_only") or not state.get("auto_propose"):
            return "finalize"
        report = state.get("report")
        session = state.get("session")
        if report is None or session is None or session.role != "reviewer":
            return "finalize"
        if report.trust.policy_action not in {PolicyAction.CONCLUDE, PolicyAction.CONCLUDE_WITH_CAVEAT}:
            return "finalize"
        return "propose"

    async def _node_intake(self, state: WorkflowState) -> dict[str, Any]:
        tenant_id = state["tenant_id"]
        incident_id = state["incident_id"]
        turn_id = state["turn_id"]

        incident = self._store.get_incident(tenant_id, incident_id)
        if incident is None:
            raise StoreNotFoundError(f"Incident {incident_id} not found")

        expected_rev = state.get("expected_revision")
        if expected_rev is not None and expected_rev != incident.revision:
            raise StoreConflictError(
                f"Expected incident revision {expected_rev}, actual {incident.revision}"
            )

        if self._is_cancelled(state):
            return {"cancelled": True, "incident": incident, "abstention_reason": "turn_cancelled"}

        clean_msg = state["clean_message"]
        self._emit(
            tenant_id,
            incident_id,
            EventType.TURN_STARTED,
            incident.revision,
            {
                "turn_id": turn_id,
                "turn_revision": state["turn_revision"],
                "modality": state.get("modality", "text"),
                "message": clean_msg,
            },
            turn_id=turn_id,
        )

        is_contradiction = _looks_like_contradiction_or_update(
            clean_msg,
            incident,
            state.get("human_context_source", "CLIENT_REPLY"),
        )
        if is_contradiction and not state.get("read_only"):
            superseded = self._store.supersede_pending_proposals(
                tenant_id,
                incident_id,
                reason="contradictory_evidence_turn",
            )
            if superseded > 0:
                self._emit(
                    tenant_id,
                    incident_id,
                    EventType.PROPOSAL_INVALIDATED,
                    incident.revision,
                    {
                        "reason": "Contradictory or updated evidence invalidated pending proposals",
                        "superseded_count": superseded,
                    },
                    turn_id=turn_id,
                )
            if incident.status != IncidentStatus.REOPENED:
                incident = self._store.update_incident_cas(
                    tenant_id,
                    incident_id,
                    incident.revision,
                    {"status": IncidentStatus.REOPENED.value},
                )
                self._emit(
                    tenant_id,
                    incident_id,
                    EventType.INCIDENT_REOPENED,
                    incident.revision,
                    {"reason": "Reopened on updated or contradictory evidence", "turn_id": turn_id},
                    turn_id=turn_id,
                )

        if not state.get("read_only") and incident.status != IncidentStatus.INVESTIGATING:
            incident = self._store.update_incident_cas(
                tenant_id,
                incident_id,
                incident.revision,
                {"status": IncidentStatus.INVESTIGATING.value},
            )

        return {
            "incident": incident,
            "is_contradiction_turn": is_contradiction,
            "cancelled": self._is_cancelled(state),
        }

    async def _node_scoped_context(self, state: WorkflowState) -> dict[str, Any]:
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        tenant_id = state["tenant_id"]
        incident = state["incident"]
        clean_msg = state["clean_message"]
        guard = get_pii_guard()

        # Bounded sandbox log query (when trace_id and SandboxClient exist)
        sandbox_logs: list[dict[str, Any]] = []
        sandbox = self._sandbox_client or _resolve_sandbox_client()
        if sandbox is not None and incident.trace_id:
            try:
                raw_logs = await sandbox.query_logs(trace_id=incident.trace_id, limit=10)
                for row in raw_logs[:10]:
                    scrubbed_msg = guard.scrub(str(row.get("message") or ""), max_chars=300).scrubbed_text
                    sandbox_logs.append(
                        {
                            "log_id": row.get("log_id"),
                            "ts": row.get("ts"),
                            "service": row.get("service"),
                            "level": row.get("level"),
                            "message": scrubbed_msg,
                        }
                    )
            except Exception as exc:
                logger.warning("Scoped sandbox log retrieval skipped: %s", exc)

        knowledge_res = search_knowledge(
            self._store,
            tenant_id=tenant_id,
            query=f"{incident.title} {clean_msg}",
            source_revision=incident.bad_sha,
            limit=4,
        )

        scoped_context = {
            "incident_id": incident.incident_id,
            "trace_id": incident.trace_id,
            "bad_sha": incident.bad_sha,
            "last_transaction": incident.last_transaction,
            "sandbox_logs": sandbox_logs,
            "knowledge_hits": knowledge_res.get("hits", []),
        }
        return {"scoped_context": scoped_context, "cancelled": self._is_cancelled(state)}

    async def _node_investigate(self, state: WorkflowState) -> dict[str, Any]:
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        incident = state["incident"]
        clean_msg = state["clean_message"]
        scoped_ctx = state.get("scoped_context") or {}
        scenario_id = _choose_scenario_id(clean_msg, state.get("selected_artifact_id"), incident)

        # Build bounded sanitized text context without leaking raw secrets/PII
        parts = [clean_msg]
        if incident.last_transaction:
            tx = incident.last_transaction
            parts.append(
                f"Sandbox transaction {tx.get('transfer_id')}: status={tx.get('status')}, "
                f"error={tx.get('error_code')}, message={tx.get('error_message')}, "
                f"clock_utc={tx.get('evaluated_clock_utc')}, clock_ist={tx.get('evaluated_clock_ist')}, "
                f"culprit={tx.get('culprit_file')}"
            )
        if scoped_ctx.get("sandbox_logs"):
            log_lines = [
                f"{l.get('log_id')} {l.get('level')} {l.get('message')}"
                for l in scoped_ctx["sandbox_logs"][:3]
            ]
            parts.append("Runtime logs: " + " | ".join(log_lines))
        combined_text = get_pii_guard().scrub(" | ".join(parts), max_chars=1450).scrubbed_text

        human_ctx: Optional[HumanContext] = None
        if incident.verified_report_ref:
            hc_src = "EVIDENCE_UPDATE" if state.get("is_contradiction_turn") else state.get("human_context_source", "CLIENT_REPLY")
            human_ctx = HumanContext(
                source=hc_src,  # type: ignore[arg-type]
                message=clean_msg[:950],
                parent_investigation_id=incident.verified_report_ref,
            )

        inv_req = InvestigationCreateRequest(
            scenario_id=scenario_id,
            text=combined_text,
            mode="live",
            human_context=human_ctx,
        )

        if self._investigation_runner is not None:
            report = await self._investigation_runner(inv_req)
        else:
            manager = get_manager()
            inv_id = await manager.start_investigation(inv_req, wait=True)
            report = await manager.wait_for_report(inv_id, timeout=15.0)
            if report is None:
                err = manager.get_error(inv_id) or "Investigation produced no report"
                return {"error": err}

        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        return {"report": report}

    async def _node_verify(self, state: WorkflowState) -> dict[str, Any]:
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        tenant_id = state["tenant_id"]
        incident_id = state["incident_id"]
        turn_id = state["turn_id"]
        incident = self._store.get_incident(tenant_id, incident_id) or state["incident"]
        report = state["report"]
        now_iso = _utc_now_iso()

        new_culprits = (
            list(report.probable_root_cause.culprit_files)
            if report.probable_root_cause
            else []
        )
        contradiction_detected = bool(
            report.withdrawn_conclusion is not None
            or (
                incident.culprit_files
                and new_culprits
                and set(new_culprits) != set(incident.culprit_files)
            )
            or (
                incident.policy_action is not None
                and report.trust.policy_action != incident.policy_action
                and report.trust.policy_action == PolicyAction.ABSTAIN
            )
        )

        if contradiction_detected and not state.get("read_only"):
            superseded = self._store.supersede_pending_proposals(
                tenant_id,
                incident_id,
                reason="verification_withdrew_prior_conclusion",
            )
            if superseded > 0:
                self._emit(
                    tenant_id,
                    incident_id,
                    EventType.PROPOSAL_INVALIDATED,
                    incident.revision,
                    {
                        "reason": "Updated verification contradicted or withdrew prior conclusion",
                        "superseded_count": superseded,
                    },
                    turn_id=turn_id,
                )
            if not state.get("is_contradiction_turn") and incident.status != IncidentStatus.REOPENED:
                incident = self._store.update_incident_cas(
                    tenant_id,
                    incident_id,
                    incident.revision,
                    {"status": IncidentStatus.REOPENED.value},
                )
                self._emit(
                    tenant_id,
                    incident_id,
                    EventType.INCIDENT_REOPENED,
                    incident.revision,
                    {"reason": "Withdrawn prior conclusion on contradictory evidence", "turn_id": turn_id},
                    turn_id=turn_id,
                )

        # Normalize report status into canonical IncidentStatus
        if report.trust.policy_action in {PolicyAction.ABSTAIN, PolicyAction.ESCALATE_SECURITY}:
            next_status = IncidentStatus.NEEDS_EVIDENCE
            abstention_reason = report.trust.rationale
        else:
            next_status = IncidentStatus.ROOT_CAUSE_VERIFIED
            abstention_reason = None

        # Merge sandbox culprit_file if verified by real sandbox transaction and InvestigationManager left culprit empty
        merged_culprits = list(new_culprits)
        if not merged_culprits and incident.last_transaction and incident.last_transaction.get("culprit_file"):
            if next_status == IncidentStatus.ROOT_CAUSE_VERIFIED:
                merged_culprits = [str(incident.last_transaction["culprit_file"])]

        guard = get_pii_guard()
        clean_summary = guard.scrub(report.summary, max_chars=1500).scrubbed_text

        if not state.get("read_only"):
            incident = self._store.update_incident_cas(
                tenant_id,
                incident_id,
                incident.revision,
                {
                    "status": next_status.value,
                    "severity": report.severity.value,
                    "ticket_class": report.ticket_class.value,
                    "owner_team": report.owner_team,
                    "culprit_files": merged_culprits,
                    "policy_action": report.trust.policy_action.value,
                    "trust_score": float(report.trust.score),
                    "verified_report_ref": report.investigation_id,
                },
            )

        artifacts = _report_to_typed_artifacts(report, incident.revision, now_iso)
        # Also materialize real sandbox LOG_EXCERPT artifacts when retrieved in scoped_context
        for log_row in (state.get("scoped_context") or {}).get("sandbox_logs", [])[:3]:
            artifacts.append(
                TypedArtifact(
                    artifact_id=f"art-sbx-{log_row.get('log_id') or uuid.uuid4().hex[:6]}",
                    kind=ArtifactKind.LOG_EXCERPT,
                    title=f"Sandbox Log {log_row.get('log_id')} ({log_row.get('level')})",
                    summary=str(log_row.get("message") or ""),
                    data=log_row,
                    verification_level="SOURCE_VALIDATED",
                    provenance_key=f"sandbox_log:{log_row.get('log_id')}@{log_row.get('ts')}",
                    revision=incident.revision,
                    created_at=now_iso,
                )
            )

        if not state.get("read_only") and artifacts:
            self._store.save_artifacts(tenant_id, incident_id, artifacts)

        self._emit(
            tenant_id,
            incident_id,
            EventType.EVIDENCE_VERIFIED if report.verified_claims_count > 0 else EventType.EVIDENCE_REJECTED,
            incident.revision,
            {
                "verified_count": report.verified_claims_count,
                "dropped_count": report.dropped_claims_count,
                "trust_score": report.trust.score,
                "policy_action": report.trust.policy_action.value,
            },
            turn_id=turn_id,
        )
        self._emit(
            tenant_id,
            incident_id,
            EventType.REPORT_READY,
            incident.revision,
            {
                "investigation_id": report.investigation_id,
                "severity": report.severity.value,
                "trust_score": report.trust.score,
                "policy_action": report.trust.policy_action.value,
                "culprit_files": merged_culprits,
                "summary": clean_summary,
                "withdrawn_conclusion": report.withdrawn_conclusion.model_dump(mode="json") if report.withdrawn_conclusion else None,
            },
            turn_id=turn_id,
        )
        self._audit(
            tenant_id,
            incident_id,
            "investigation_verified",
            {
                "report_id": report.investigation_id,
                "trust_score": report.trust.score,
                "policy_action": report.trust.policy_action.value,
                "culprit_files": merged_culprits,
            },
        )

        return {
            "incident": incident,
            "artifacts": artifacts,
            "assistant_message": clean_summary,
            "abstention_reason": abstention_reason,
        }

    async def _node_propose(self, state: WorkflowState) -> dict[str, Any]:
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        incident = state["incident"]
        session = state["session"]
        report = state["report"]
        import os as _os
        repo = (
            _os.getenv("GITHUB_SANDBOX_REPO")
            or _os.getenv("GITHUB_REPO")
            or "mahesh-mettireddy/causecall"
        ).strip()
        jira_proj = (_os.getenv("JIRA_PROJECT") or "CC").strip().upper()
        req = ProposalCreateRequest(
            action_kind=ActionKind.COMPOSITE_REMEDIATION,
            severity=Severity(report.severity.value),
            assignee=incident.owner_assignee or "oncall-payments",
            owner_team=incident.owner_team,
            title=f"Remediate {incident.title[:120]}",
            description=state.get("assistant_message") or incident.description,
            target_repo=repo,
            target_jira_project=jira_proj,
            fixed_artifact_id="fixed",
            expected_incident_revision=incident.revision,
        )
        proposal = self._action_service.propose(
            session=session,
            incident_id=incident.incident_id,
            req=req,
            turn_id=state["turn_id"],
        )
        updated_inc = self._store.get_incident(session.tenant_id, incident.incident_id) or incident
        return {"proposal_id": proposal.proposal_id, "incident": updated_inc}

    async def _node_await_decision(self, state: WorkflowState) -> dict[str, Any]:
        # Interrupt/wait boundary: persistent state is at AWAITING_APPROVAL; HTTP turn returns cleanly.
        return {}

    async def _node_finalize(self, state: WorkflowState) -> dict[str, Any]:
        tenant_id = state["tenant_id"]
        incident_id = state["incident_id"]
        turn_id = state["turn_id"]
        turn_rev = state["turn_revision"]
        try:
            if state.get("cancelled"):
                latest = self._store.get_incident(tenant_id, incident_id) or state.get("incident")
                rev = latest.revision if latest else 1
                if latest is not None:
                    self._emit(
                        tenant_id,
                        incident_id,
                        EventType.TURN_CANCELLED,
                        rev,
                        {"turn_id": turn_id, "turn_revision": turn_rev, "reason": "Superseded or interrupted by barge-in"},
                        turn_id=turn_id,
                    )
                return {
                    "incident": latest,
                    "abstention_reason": state.get("abstention_reason") or "turn_cancelled",
                    "assistant_message": "Turn cancelled due to newer user interruption; committed state preserved.",
                }
            if state.get("error"):
                latest = self._store.get_incident(tenant_id, incident_id) or state.get("incident")
                rev = latest.revision if latest else 1
                if latest is not None:
                    self._emit(
                        tenant_id,
                        incident_id,
                        EventType.ERROR,
                        rev,
                        {"turn_id": turn_id, "message": state["error"]},
                        turn_id=turn_id,
                    )
                return {"assistant_message": str(state["error"])}
            return {}
        finally:
            self._coordinator.finish_turn(tenant_id, incident_id, turn_rev)

    async def run_turn(
        self,
        *,
        session: DemoSessionInfo,
        incident_id: str,
        req: TurnRequest,
        auto_propose: bool = False,
        read_only: bool = False,
        human_context_source: str = "CLIENT_REPLY",
    ) -> TurnResponse:
        """Execute one LangGraph turn against a tenant-scoped incident."""
        guard = get_pii_guard()
        clean_msg = guard.scrub(req.message, max_chars=2000).scrubbed_text
        turn_id = f"turn-{uuid.uuid4().hex[:10]}"
        turn_rev = self._coordinator.begin_turn(session.tenant_id, incident_id)

        initial: WorkflowState = {
            "tenant_id": session.tenant_id,
            "actor_id": session.actor_id,
            "session_id": session.session_id,
            "session": session,
            "incident_id": incident_id,
            "turn_id": turn_id,
            "turn_revision": turn_rev,
            "clean_message": clean_msg,
            "selected_artifact_id": req.selected_artifact_id,
            "expected_revision": req.expected_revision,
            "modality": req.modality,
            "auto_propose": auto_propose,
            "read_only": read_only,
            "human_context_source": human_context_source,
            "cancelled": False,
        }
        final_state: WorkflowState = await self._graph.ainvoke(initial)

        incident = final_state.get("incident") or self._store.get_incident(session.tenant_id, incident_id)
        if incident is None:
            raise StoreNotFoundError(f"Incident {incident_id} not found")
        report = final_state.get("report")
        return TurnResponse(
            turn_id=turn_id,
            incident_id=incident_id,
            revision=incident.revision,
            status=incident.status,
            assistant_message=str(final_state.get("assistant_message") or incident.description),
            report_id=report.investigation_id if report else incident.verified_report_ref,
            proposal_id=final_state.get("proposal_id"),
            artifacts=list(final_state.get("artifacts") or []),
            abstention_reason=final_state.get("abstention_reason"),
        )


async def run_shared_chat_investigation(
    *,
    clean_message: str,
    scenario_id: str = "CUSTOM",
    attachments_summary: str = "",
    live_summary: str = "",
) -> ReportOutput:
    """Shared deterministic InvestigationManager entrypoint for read-only chat/A2A bridges."""
    parts = [clean_message]
    if attachments_summary:
        parts.append(attachments_summary)
    if live_summary:
        parts.append(live_summary)
    combined = get_pii_guard().scrub("\n".join(parts), max_chars=1450).scrubbed_text
    manager = get_manager()
    inv_id = await manager.start_investigation(
        InvestigationCreateRequest(
            scenario_id=scenario_id,
            text=combined,
            mode="live",
        ),
        wait=True,
    )
    report = await manager.wait_for_report(inv_id, timeout=15.0)
    if report is None:
        raise RuntimeError(manager.get_error(inv_id) or "Shared investigation did not complete")
    return report
