"""Thin LangGraph StateGraph workflow controller wrapping InvestigationManager."""

from __future__ import annotations

import asyncio
import importlib
import logging
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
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
    IndependentVerificationSummary,
    ProposalCreateRequest,
    RoutingDecision,
    TurnRequest,
    TurnResponse,
    TypedArtifact,
    canonical_json_dumps,
)
from causecall.knowledge import search_knowledge
from causecall.ports import SandboxClient, StateStore
from causecall.store import StoreConflictError, StoreNotFoundError, StoreQuotaError
from engine.ai_runtime import get_ai_runtime, get_flash_model, get_pro_model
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

DEFAULT_CONTEXT_TOKEN_BUDGET = 32_000
COMPACTION_THRESHOLD_RATIO = 0.70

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

    def has_active_tenant_turn(self, tenant_id: str) -> bool:
        prefix = f"{tenant_id}:"
        with self._lock:
            return any(k.startswith(prefix) and bool(tasks) for k, tasks in self._active_tasks.items())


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
    ask_only: bool
    human_context_source: str
    steering_action: Optional[str]
    attachment_ids: list[str]
    is_contradiction_turn: bool
    cancelled: bool
    paused: bool
    stopped: bool
    actions_blocked: bool
    abstention_reason: Optional[str]
    incident: IncidentRecord
    scoped_context: dict[str, Any]
    routing: RoutingDecision
    independent_verification: IndependentVerificationSummary
    measurements: dict[str, Any]
    report: ReportOutput
    artifacts: list[TypedArtifact]
    proposal_id: Optional[str]
    assistant_message: str
    error: Optional[str]


def estimate_tokens(obj: Any) -> int:
    """Rough deterministic token estimator (~4 chars/token)."""
    raw = obj if isinstance(obj, str) else canonical_json_dumps(obj)
    return max(1, len(raw) // 4)


def compact_workflow_context(
    scoped_context: dict[str, Any],
    *,
    token_budget: int = DEFAULT_CONTEXT_TOKEN_BUDGET,
    threshold_ratio: float = COMPACTION_THRESHOLD_RATIO,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """
    Compact verbose context bodies when usage exceeds ~70% of the 32k token budget,
    strictly preserving IDs, hashes, versions, and receipts.
    """
    tokens_before = estimate_tokens(scoped_context)
    threshold_tokens = int(token_budget * threshold_ratio)
    if tokens_before <= threshold_tokens:
        return scoped_context, {
            "context_compacted": False,
            "context_tokens_before": tokens_before,
            "context_tokens_after": tokens_before,
            "context_token_budget": token_budget,
        }

    last_tx = scoped_context.get("last_transaction")
    compact_tx = None
    if isinstance(last_tx, dict):
        compact_tx = {
            k: last_tx.get(k)
            for k in (
                "transfer_id",
                "trace_id",
                "status",
                "artifact_id",
                "runtime_sha",
                "error_code",
                "culprit_file",
                "culprit_line",
                "evaluated_clock_utc",
                "evaluated_clock_ist",
            )
            if last_tx.get(k) is not None
        }

    compact_logs = [
        {
            "log_id": row.get("log_id"),
            "ts": row.get("ts"),
            "service": row.get("service"),
            "level": row.get("level"),
            "message": str(row.get("message") or "")[:140],
        }
        for row in (scoped_context.get("sandbox_logs") or [])[:5]
        if isinstance(row, dict)
    ]

    compact_hits = [
        {
            "doc_id": hit.get("doc_id"),
            "section": hit.get("section"),
            "source_kind": hit.get("source_kind"),
            "source_revision": hit.get("source_revision"),
            "snippet": str(hit.get("snippet") or "")[:160],
        }
        for hit in (scoped_context.get("knowledge_hits") or [])[:3]
        if isinstance(hit, dict)
    ]

    compact_atts = [
        {
            "attachment_id": att.get("attachment_id"),
            "filename": att.get("filename"),
            "sha256": att.get("sha256"),
            "size_bytes": att.get("size_bytes"),
            "gcs_uri": att.get("gcs_uri"),
            "preview": str(att.get("preview") or att.get("scrubbed_content") or "")[:200],
        }
        for att in (scoped_context.get("attachments") or [])[:5]
        if isinstance(att, dict)
    ]

    compacted = {
        "incident_id": scoped_context.get("incident_id"),
        "incident_revision": scoped_context.get("incident_revision"),
        "trace_id": scoped_context.get("trace_id"),
        "bad_sha": scoped_context.get("bad_sha"),
        "fixed_sha": scoped_context.get("fixed_sha"),
        "active_artifact_id": scoped_context.get("active_artifact_id"),
        "signature": scoped_context.get("signature"),
        "culprit_files": list(scoped_context.get("culprit_files") or []),
        "preserved_receipts": list(scoped_context.get("preserved_receipts") or []),
        "preserved_proposal_hashes": list(scoped_context.get("preserved_proposal_hashes") or []),
        "preserved_operation_ids": list(scoped_context.get("preserved_operation_ids") or []),
        "last_transaction": compact_tx,
        "sandbox_logs": compact_logs,
        "knowledge_hits": compact_hits,
        "attachments": compact_atts,
        "compacted": True,
    }
    tokens_after = estimate_tokens(compacted)
    return compacted, {
        "context_compacted": True,
        "context_tokens_before": tokens_before,
        "context_tokens_after": tokens_after,
        "context_token_budget": token_budget,
    }


def compute_3d_routing(
    *,
    clean_message: str,
    incident: IncidentRecord,
    scoped_context: dict[str, Any],
    steering_action: Optional[str],
    auto_propose: bool,
    is_contradiction_turn: bool,
) -> RoutingDecision:
    """
    3D Routing across (technical_complexity, evidence_uncertainty, action_risk):
      - direct  -> gemini-4-hydrogen (0-1 specialist)
      - routine -> gemini-4-hydrogen (<=3 specialists)
      - complex -> gemini-4-argon    (max 3 specialists, triggers conditional Goldfish)
    """
    low = clean_message.lower()
    mentioned_files = re.findall(r"[a-zA-Z0-9_./-]+\.py\b", clean_message)
    complex_terms = (
        "race", "concurrent", "idempotency", "duplicate", "decimal", "rounding",
        "cutoff", "timezone", "ist", "utc", "daily_limit", "1,00,000", "100000",
        "contradict", "supersede", "security", "injection", "regression", "crash",
    )
    is_direct_howto = any(
        tok in low for tok in ("how do i", "how to", "guide", "documentation", "what is the status", "status?")
    ) and not mentioned_files and not auto_propose and not incident.last_transaction

    if is_contradiction_turn or len(mentioned_files) > 1 or any(t in low for t in complex_terms) or len(clean_message) >= 220:
        tech_complexity = "high"
    elif is_direct_howto or len(clean_message.split()) <= 6:
        tech_complexity = "low"
    else:
        tech_complexity = "medium"

    has_runtime_evidence = bool(incident.last_transaction) or bool(scoped_context.get("sandbox_logs")) or bool(scoped_context.get("attachments"))
    if is_direct_howto and not is_contradiction_turn and steering_action != "redirect":
        ev_uncertainty = "low"
    elif is_contradiction_turn or steering_action == "redirect" or (not has_runtime_evidence and not re.search(r"TXN-[A-Z0-9]+|S(?:0[1-9]|1[0-1])", clean_message, re.IGNORECASE)):
        ev_uncertainty = "high"
    elif has_runtime_evidence and (mentioned_files or re.search(r"TXN-[A-Z0-9]+|S(?:0[1-9]|1[0-1])", clean_message, re.IGNORECASE)):
        ev_uncertainty = "low"
    else:
        ev_uncertainty = "medium"

    remediation_intent = any(
        k in low for k in ("fix", "patch", "propose", "stage", "deploy", "remediate", "pr", "jira", "approve")
    )
    if auto_propose or remediation_intent or incident.severity == Severity.P1 or incident.status in {
        IncidentStatus.AWAITING_APPROVAL,
        IncidentStatus.REMEDIATION_STAGED,
    }:
        action_risk = "high"
    elif is_direct_howto:
        action_risk = "none"
    else:
        action_risk = "low"

    if tech_complexity == "low" and action_risk == "none" and ev_uncertainty in {"low", "medium"} and not is_contradiction_turn:
        return RoutingDecision(
            route="direct",
            technical_complexity=tech_complexity,
            evidence_uncertainty=ev_uncertainty,
            action_risk=action_risk,
            model=get_flash_model(),
            specialists=["KnowledgeAgent"],
            trigger_goldfish=False,
            rationale="Direct low-complexity informational query routed to fast Hydrogen model.",
        )

    # Select up to 3 prioritized specialists
    candidate_specialists: list[str] = []
    if has_runtime_evidence or "log" in low or "error" in low or "failed" in low:
        candidate_specialists.append("LogsAgent")
    if mentioned_files or tech_complexity in {"medium", "high"} or "code" in low or ".py" in low:
        candidate_specialists.append("CodeAgent")
    if incident.last_transaction or re.search(r"TXN-[A-Z0-9]+", clean_message, re.IGNORECASE):
        candidate_specialists.append("RecordAgent")
    if "known error" in low or "holiday" in low or "history" in low:
        candidate_specialists.append("HistoryAgent")
    candidate_specialists.append("KnowledgeAgent")
    selected_specialists = list(dict.fromkeys(candidate_specialists))[:3]

    is_complex = (
        tech_complexity == "high"
        or ev_uncertainty == "high"
        or action_risk == "high"
        or is_contradiction_turn
    )
    if is_complex:
        return RoutingDecision(
            route="complex",
            technical_complexity=tech_complexity,
            evidence_uncertainty=ev_uncertainty,
            action_risk=action_risk,
            model=get_pro_model(),
            specialists=selected_specialists,
            trigger_goldfish=True,
            rationale=(
                f"Complex 3D route ({tech_complexity}/{ev_uncertainty}/{action_risk}) -> "
                f"{get_pro_model()} with max {len(selected_specialists)} specialists and Goldfish verification."
            ),
        )

    return RoutingDecision(
        route="routine",
        technical_complexity=tech_complexity,
        evidence_uncertainty=ev_uncertainty,
        action_risk=action_risk,
        model=get_flash_model(),
        specialists=selected_specialists,
        trigger_goldfish=False,
        rationale=f"Routine 3D route ({tech_complexity}/{ev_uncertainty}/{action_risk}) -> {get_flash_model()}.",
    )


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
    is_live_sandbox = bool(
        incident.last_transaction
        or str(incident.trace_id or "").startswith("trace-TXN-SBX-")
        or str(incident.title or "").startswith("[Sandbox]")
    )
    if is_live_sandbox:
        return "CUSTOM"
    match = re.search(r"\b(S(?:0[1-9]|1[0-1]))\b", clean_message)
    if match:
        return match.group(1)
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
        graph.add_node("ask_clarify", self._node_ask_clarify)
        graph.add_node("scoped_context", self._node_scoped_context)
        graph.add_node("investigate", self._node_investigate)
        graph.add_node("verify", self._node_verify)
        graph.add_node("goldfish_verify", self._node_goldfish_verify)
        graph.add_node("propose", self._node_propose)
        graph.add_node("await_decision", self._node_await_decision)
        graph.add_node("finalize", self._node_finalize)

        graph.add_edge(START, "intake")
        graph.add_conditional_edges(
            "intake",
            lambda s: "finalize"
            if (s.get("cancelled") or s.get("paused") or s.get("stopped"))
            else ("ask_clarify" if s.get("ask_only") else "scoped_context"),
            {"finalize": "finalize", "ask_clarify": "ask_clarify", "scoped_context": "scoped_context"},
        )
        graph.add_edge("ask_clarify", "finalize")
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
            lambda s: "finalize" if s.get("cancelled") else "goldfish_verify",
            {"finalize": "finalize", "goldfish_verify": "goldfish_verify"},
        )
        graph.add_conditional_edges(
            "goldfish_verify",
            self._route_after_verify,
            {"propose": "propose", "finalize": "finalize"},
        )
        graph.add_edge("propose", "await_decision")
        graph.add_edge("await_decision", "finalize")
        graph.add_edge("finalize", END)
        return graph.compile()

    def _route_after_verify(self, state: WorkflowState) -> str:
        if (
            state.get("cancelled")
            or state.get("paused")
            or state.get("stopped")
            or state.get("actions_blocked")
            or state.get("read_only")
            or not state.get("auto_propose")
        ):
            return "finalize"
        report = state.get("report")
        session = state.get("session")
        if report is None or session is None or session.role != "reviewer":
            return "finalize"
        if report.trust.policy_action not in {PolicyAction.CONCLUDE, PolicyAction.CONCLUDE_WITH_CAVEAT}:
            return "finalize"
        iv = state.get("independent_verification")
        if iv is not None and iv.invoked and iv.status in {"disputed", "blocked_budget", "unavailable", "clarification_needed"}:
            return "finalize"
        return "propose"

    def _save_checkpoint_safe(
        self,
        tenant_id: str,
        incident_id: str,
        *,
        turn_id: str,
        step_name: str,
        revision: int,
        status: str,
        payload: dict[str, Any],
    ) -> None:
        if hasattr(self._store, "save_checkpoint"):
            try:
                self._store.save_checkpoint(  # type: ignore[attr-defined]
                    tenant_id,
                    incident_id,
                    {
                        "turn_id": turn_id,
                        "step_name": step_name,
                        "revision": revision,
                        "status": status,
                        **payload,
                    },
                )
            except Exception as exc:
                logger.warning("Checkpoint save skipped (%s): %s", step_name, exc)

    async def _node_intake(self, state: WorkflowState) -> dict[str, Any]:
        tenant_id = state["tenant_id"]
        incident_id = state["incident_id"]
        turn_id = state["turn_id"]
        steering = state.get("steering_action")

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
        if steering == "pause":
            self._save_checkpoint_safe(
                tenant_id,
                incident_id,
                turn_id=turn_id,
                step_name="intake_pause",
                revision=incident.revision,
                status="paused",
                payload={"clean_message": clean_msg, "selected_artifact_id": state.get("selected_artifact_id")},
            )
            self._emit(
                tenant_id,
                incident_id,
                EventType.TURN_PAUSED,
                incident.revision,
                {"turn_id": turn_id, "reason": clean_msg or "paused_by_operator"},
                turn_id=turn_id,
            )
            return {
                "incident": incident,
                "paused": True,
                "actions_blocked": True,
                "abstention_reason": "paused_by_operator",
                "assistant_message": "Investigation paused and durable checkpoint saved.",
            }

        if steering == "stop":
            latest_stop = self._store.get_incident(tenant_id, incident_id) or incident
            if not state.get("read_only") and latest_stop.status == IncidentStatus.INVESTIGATING:
                next_stop_status = (
                    IncidentStatus.REOPENED
                    if latest_stop.verified_report_ref
                    else IncidentStatus.DETECTED
                )
                try:
                    incident = self._store.update_incident_cas(
                        tenant_id,
                        incident_id,
                        latest_stop.revision,
                        {"status": next_stop_status.value},
                    )
                except StoreConflictError:
                    incident = self._store.get_incident(tenant_id, incident_id) or latest_stop
            self._save_checkpoint_safe(
                tenant_id,
                incident_id,
                turn_id=turn_id,
                step_name="intake_stop",
                revision=incident.revision,
                status="stopped",
                payload={"clean_message": clean_msg},
            )
            self._emit(
                tenant_id,
                incident_id,
                EventType.TURN_CANCELLED,
                incident.revision,
                {"turn_id": turn_id, "turn_revision": state["turn_revision"], "reason": "stopped_by_operator"},
                turn_id=turn_id,
            )
            return {
                "incident": incident,
                "stopped": True,
                "actions_blocked": True,
                "abstention_reason": "stopped_by_operator",
                "assistant_message": "Investigation stopped by operator; committed state preserved.",
            }

        resumed_updates: dict[str, Any] = {}
        if steering == "resume":
            cp = self._store.get_checkpoint(tenant_id, incident_id) if hasattr(self._store, "get_checkpoint") else None  # type: ignore[attr-defined]
            self._emit(
                tenant_id,
                incident_id,
                EventType.TURN_RESUMED,
                incident.revision,
                {
                    "turn_id": turn_id,
                    "checkpoint_id": cp.get("checkpoint_id") if cp else None,
                    "resumed_from_step": cp.get("step_name") if cp else "intake",
                },
                turn_id=turn_id,
            )
            if cp and isinstance(cp.get("selected_artifact_id"), str) and not state.get("selected_artifact_id"):
                resumed_updates["selected_artifact_id"] = cp["selected_artifact_id"]

        self._emit(
            tenant_id,
            incident_id,
            EventType.TURN_STARTED,
            incident.revision,
            {
                "turn_id": turn_id,
                "turn_revision": state["turn_revision"],
                "modality": state.get("modality", "text"),
                "steering_action": steering,
                "message": clean_msg,
            },
            turn_id=turn_id,
        )

        if steering == "redirect":
            if not state.get("read_only"):
                superseded = self._store.supersede_pending_proposals(
                    tenant_id,
                    incident_id,
                    reason="investigation_redirected",
                )
                if superseded > 0:
                    self._emit(
                        tenant_id,
                        incident_id,
                        EventType.PROPOSAL_INVALIDATED,
                        incident.revision,
                        {"reason": "Investigation redirected by operator", "superseded_count": superseded},
                        turn_id=turn_id,
                    )
            self._emit(
                tenant_id,
                incident_id,
                EventType.INVESTIGATION_REDIRECTED,
                incident.revision,
                {"turn_id": turn_id, "new_focus": clean_msg},
                turn_id=turn_id,
            )

        effective_source = (
            "DEV_STEER"
            if steering in {"guide", "redirect"}
            else state.get("human_context_source", "CLIENT_REPLY")
        )
        is_contradiction = _looks_like_contradiction_or_update(
            clean_msg,
            incident,
            effective_source,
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

        has_existing_evidence = bool(
            incident.verified_report_ref or self._store.list_artifacts(tenant_id, incident_id)
        )
        ask_only = bool(state.get("read_only") and has_existing_evidence)

        return {
            "incident": incident,
            "human_context_source": effective_source,
            "is_contradiction_turn": is_contradiction,
            "ask_only": ask_only,
            "read_only": ask_only,
            "cancelled": self._is_cancelled(state),
            **resumed_updates,
        }

    async def _node_ask_clarify(self, state: WorkflowState) -> dict[str, Any]:
        """Answer follow-up questions strictly from existing verified evidence without re-running specialists or bumping revision."""
        tenant_id = state["tenant_id"]
        incident_id = state["incident_id"]
        turn_id = state["turn_id"]
        incident = self._store.get_incident(tenant_id, incident_id) or state["incident"]
        clean_msg = state["clean_message"]

        artifacts = self._store.list_artifacts(tenant_id, incident_id)
        proposals = self._store.list_proposals(tenant_id, incident_id)
        verifications = self._store.list_verifications(tenant_id, incident_id)
        latest_prop = next((p for p in reversed(proposals) if p.status == "pending"), proposals[-1] if proposals else None)

        evidence_lines = [
            f"- [{a.kind.value}] {a.title}: {a.summary[:240]}"
            for a in artifacts[:6]
        ]
        tx = incident.last_transaction or {}
        tx_summary = (
            f"Last sandbox tx: status={tx.get('status')}, error={tx.get('error_code')}, "
            f"culprit={tx.get('culprit_file')}, amount_minor={tx.get('amount_minor')}, fee_minor={tx.get('fee_minor')}"
            if tx
            else "No sandbox tx snapshot."
        )
        verif_summary = (
            f"Latest regression verification: passed={verifications[-1].passed}, sha={verifications[-1].runtime_sha[:10]}"
            if verifications
            else "No post-fix regression verification yet."
        )
        prop_summary = (
            f"Latest proposal {latest_prop.proposal_id} (rev {latest_prop.action_revision}, status={latest_prop.status}): {latest_prop.action_kind.value}"
            if latest_prop
            else "No remediation proposal drafted yet."
        )

        answer: Optional[str] = None
        runtime = get_ai_runtime()
        if runtime.status.configured:
            try:
                prompt = (
                    "You are CauseCall answering a read-only operator follow-up question.\n"
                    "Use ONLY the verified incident context below. Do not invent facts or change the root cause.\n"
                    f"Incident: {incident.incident_id} | Status: {incident.status.value} | Revision: {incident.revision} | "
                    f"Culprit files: {incident.culprit_files}\n"
                    f"{tx_summary}\n{prop_summary}\n{verif_summary}\n"
                    "Verified artifacts:\n" + ("\n".join(evidence_lines) or "- None") + "\n\n"
                    f"Operator question: {clean_msg}"
                )
                resp = await runtime.generate_text(
                    prompt=prompt,
                    model=get_flash_model(),
                    max_output_tokens=360,
                    temperature=0.1,
                )
                candidate = (resp.text or "").strip()
                if candidate:
                    answer = candidate
            except Exception as exc:
                logger.info("Ask/Clarify model fallback to deterministic evidence summary: %s", exc)

        if not answer:
            culprit_str = ", ".join(incident.culprit_files) if incident.culprit_files else "the verified trace findings"
            top_ev = artifacts[0].summary if artifacts else incident.description
            answer = (
                f"Based on the verified evidence for {incident.incident_id} (rev {incident.revision}, {incident.status.value}), "
                f"the identified culprit scope is {culprit_str}. {top_ev[:360]} "
                f"({prop_summary}. {verif_summary}.)"
            )

        clean_answer = get_pii_guard().scrub(answer, max_chars=1500).scrubbed_text
        self._emit(
            tenant_id,
            incident_id,
            EventType.TRANSCRIPT_FINAL,
            incident.revision,
            {
                "role": "assistant",
                "text": clean_answer,
                "turn_id": turn_id,
                "read_only": True,
                "modality": state.get("modality", "text"),
            },
            turn_id=turn_id,
        )
        return {
            "incident": incident,
            "artifacts": artifacts,
            "proposal_id": latest_prop.proposal_id if latest_prop else None,
            "assistant_message": clean_answer,
            "measurements": {"route": "ask_clarify", "read_only": True},
        }

    async def _node_scoped_context(self, state: WorkflowState) -> dict[str, Any]:
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        tenant_id = state["tenant_id"]
        incident = state["incident"]
        clean_msg = state["clean_message"]
        guard = get_pii_guard()

        # Bounded sandbox log & revision query (when SandboxClient exists)
        sandbox_logs: list[dict[str, Any]] = []
        culprit_code_snippet: Optional[str] = None
        sandbox_runtime_meta: dict[str, Any] = {}
        sandbox = self._sandbox_client or _resolve_sandbox_client()
        if sandbox is not None and incident.trace_id:
            try:
                raw_logs = await sandbox.query_logs(
                    trace_id=incident.trace_id,
                    tenant_id=tenant_id,
                    limit=10,
                )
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
        if sandbox is not None and hasattr(sandbox, "get_revision"):
            try:
                rev = await sandbox.get_revision(incident.active_artifact_id, tenant_id=tenant_id)
                if isinstance(rev, dict):
                    sandbox_runtime_meta = {
                        "runtime_sha": rev.get("runtime_sha"),
                        "active_artifact_id": rev.get("active_artifact_id") or rev.get("artifact_id"),
                        "staged_modules": rev.get("staged_modules") or [],
                    }
                    files_map = rev.get("files") if isinstance(rev.get("files"), dict) else {}
                    tx_culprit = (
                        str((incident.last_transaction or {}).get("culprit_file") or "")
                        or (incident.culprit_files[0] if incident.culprit_files else "")
                    )
                    if tx_culprit and tx_culprit in files_map and isinstance(files_map[tx_culprit], dict):
                        raw_code = str(files_map[tx_culprit].get("content") or "")
                        culprit_code_snippet = f"{tx_culprit}:\n" + raw_code[:700]
            except Exception as exc:
                logger.warning("Scoped sandbox revision retrieval skipped: %s", exc)

        knowledge_res = search_knowledge(
            self._store,
            tenant_id=tenant_id,
            query=f"{incident.title} {clean_msg}",
            source_revision=incident.bad_sha,
            limit=4,
        )

        # Load scoped attachments referenced by TurnRequest or attached to incident
        attachments: list[dict[str, Any]] = []
        if hasattr(self._store, "list_attachments"):
            try:
                all_atts = self._store.list_attachments(tenant_id, incident.incident_id)  # type: ignore[attr-defined]
                req_att_ids = set(state.get("attachment_ids") or [])
                for att in all_atts:
                    if not req_att_ids or att.get("attachment_id") in req_att_ids:
                        attachments.append(att)
            except Exception as exc:
                logger.warning("Scoped attachment retrieval skipped: %s", exc)

        proposals = self._store.list_proposals(tenant_id, incident.incident_id)
        operations = self._store.list_operations(tenant_id, incident.incident_id)
        preserved_receipts = [
            {"receipt_id": r.receipt_id, "provider": r.provider, "external_id": r.external_id, "status": r.status.value}
            for op in operations
            for r in op.receipts
        ]

        raw_context: dict[str, Any] = {
            "incident_id": incident.incident_id,
            "incident_revision": incident.revision,
            "trace_id": incident.trace_id,
            "bad_sha": incident.bad_sha,
            "fixed_sha": incident.fixed_sha,
            "active_artifact_id": incident.active_artifact_id,
            "signature": incident.signature,
            "culprit_files": list(incident.culprit_files),
            "preserved_proposal_hashes": [p.canonical_hash for p in proposals[-5:]],
            "preserved_operation_ids": [op.operation_id for op in operations[-5:]],
            "preserved_receipts": preserved_receipts[-10:],
            "last_transaction": incident.last_transaction,
            "sandbox_logs": sandbox_logs,
            "sandbox_runtime": sandbox_runtime_meta,
            "culprit_code_snippet": culprit_code_snippet,
            "knowledge_hits": knowledge_res.get("hits", []),
            "attachments": attachments,
        }
        scoped_context, compact_metrics = compact_workflow_context(raw_context)

        routing = compute_3d_routing(
            clean_message=clean_msg,
            incident=incident,
            scoped_context=scoped_context,
            steering_action=state.get("steering_action"),
            auto_propose=bool(state.get("auto_propose")),
            is_contradiction_turn=bool(state.get("is_contradiction_turn")),
        )
        self._emit(
            tenant_id,
            incident.incident_id,
            EventType.ROUTE_SELECTED,
            incident.revision,
            routing.model_dump(mode="json"),
            turn_id=state["turn_id"],
        )
        for spec_name in routing.specialists[:3]:
            self._emit(
                tenant_id,
                incident.incident_id,
                EventType.SPECIALIST_STARTED,
                incident.revision,
                {"specialist": spec_name, "route": routing.route, "model": routing.model},
                turn_id=state["turn_id"],
            )

        if not state.get("read_only"):
            self._save_checkpoint_safe(
                tenant_id,
                incident.incident_id,
                turn_id=state["turn_id"],
                step_name="scoped_context",
                revision=incident.revision,
                status="running",
                payload={"routing": routing.model_dump(mode="json"), "measurements": compact_metrics},
            )

        return {
            "scoped_context": scoped_context,
            "routing": routing,
            "measurements": {**compact_metrics, "route": routing.route, "model": routing.model},
            "cancelled": self._is_cancelled(state),
        }

    async def _node_investigate(self, state: WorkflowState) -> dict[str, Any]:
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        incident = state["incident"]
        clean_msg = state["clean_message"]
        scoped_ctx = state.get("scoped_context") or {}
        routing = state.get("routing")
        session = state.get("session")
        scenario_id = _choose_scenario_id(clean_msg, state.get("selected_artifact_id"), incident)

        if session is not None:
            tool_cost = max(1, len(routing.specialists) if routing else 1)
            try:
                updated_sess = self._store.consume_session_quota(
                    session.session_id,
                    tool_calls=tool_cost,
                    for_verification=False,
                )
                state = {**state, "session": updated_sess}
            except StoreNotFoundError:
                pass
            except StoreQuotaError as exc:
                return {"actions_blocked": True, "error": str(exc)}

        # Build bounded sanitized text context without leaking raw secrets/PII
        parts = [clean_msg]
        if incident.last_transaction:
            tx = incident.last_transaction
            amount_inr = tx.get("amount")
            if amount_inr is None and tx.get("amount_minor") is not None:
                amount_inr = round(float(tx["amount_minor"]) / 100.0, 2)
            parts.append(
                f"Sandbox transaction {tx.get('transfer_id')}: status={tx.get('status')}, "
                f"amount_inr={amount_inr}, amount_minor={tx.get('amount_minor')}, "
                f"error={tx.get('error_code')}, message={tx.get('error_message')}, "
                f"clock_utc={tx.get('evaluated_clock_utc')}, clock_ist={tx.get('evaluated_clock_ist')}, "
                f"culprit={tx.get('culprit_file')}:{tx.get('culprit_line')}"
            )
        if scoped_ctx.get("culprit_code_snippet"):
            parts.append("Active runtime code: " + str(scoped_ctx["culprit_code_snippet"])[:450])
        if scoped_ctx.get("sandbox_logs"):
            log_lines = [
                f"{l.get('log_id')} {l.get('level')} {l.get('message')}"
                for l in scoped_ctx["sandbox_logs"][:3]
            ]
            parts.append("Runtime logs: " + " | ".join(log_lines))
        if scoped_ctx.get("attachments"):
            att_lines = [
                f"[Attachment {a.get('attachment_id')}: {a.get('filename')} sha256={str(a.get('sha256',''))[:12]}] "
                f"{str(a.get('scrubbed_content') or a.get('preview') or '')[:220]}"
                for a in scoped_ctx["attachments"][:3]
            ]
            parts.append("Attachments: " + " | ".join(att_lines))
        combined_text = get_pii_guard().scrub(" | ".join(parts), max_chars=1450).scrubbed_text

        human_ctx: Optional[HumanContext] = None
        if incident.verified_report_ref or state.get("steering_action") in {"guide", "redirect"}:
            hc_src = (
                "EVIDENCE_UPDATE"
                if state.get("is_contradiction_turn")
                else state.get("human_context_source", "CLIENT_REPLY")
            )
            human_ctx = HumanContext(
                source=hc_src,  # type: ignore[arg-type]
                message=clean_msg[:950],
                parent_investigation_id=incident.verified_report_ref,
            )

        budget_cap = min(12, max(4, len(routing.specialists) * 4)) if (routing is not None and routing.specialists) else 12
        disable_pro = bool(routing is not None and (routing.route != "complex" or routing.model == get_flash_model()))
        if not disable_pro and session is not None:
            try:
                latest_s = self._store.get_session(session.session_id) or session
                cfg = self._store.get_runtime_quota_config() if hasattr(self._store, "get_runtime_quota_config") else None
                eff_argon = (
                    min(latest_s.argon_calls_limit, cfg.complex_escalations_per_session_limit)
                    if cfg is not None
                    else latest_s.argon_calls_limit
                )
                if latest_s.argon_calls_used >= eff_argon:
                    disable_pro = True
            except Exception:
                pass
        inv_req = InvestigationCreateRequest(
            scenario_id=scenario_id,
            text=combined_text,
            mode="live",
            human_context=human_ctx,
            tool_budget_override=budget_cap,
            disable_pro_escalation=disable_pro,
        )

        from engine.adapters.live_adapter import use_live_tenant_id

        with use_live_tenant_id(state["tenant_id"]):
            if self._investigation_runner is not None:
                report = await self._investigation_runner(inv_req)
            else:
                manager = get_manager()
                inv_id = await manager.start_investigation(inv_req, wait=True)
                report = await manager.wait_for_report(inv_id, timeout=120.0)
                if report is None:
                    err = manager.get_error(inv_id) or "Investigation produced no report"
                    return {"error": err}

        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        return {"report": report, "session": state.get("session")}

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

    async def _node_goldfish_verify(self, state: WorkflowState) -> dict[str, Any]:
        """
        Conditional Independent Goldfish Verification:
          - Triggered ONLY on complex / conflicting evidence / high-risk remediation
          - Uses fresh read-only context WITHOUT Elephant's prior hypothesis
          - Max 1 challenge + 1 bounded correction
          - Counts against session argon_calls_used <= 2
          - Blocks actions if unresolved or over budget
        """
        if self._is_cancelled(state):
            return {"cancelled": True, "abstention_reason": "turn_cancelled"}

        tenant_id = state["tenant_id"]
        incident = state["incident"]
        turn_id = state["turn_id"]
        report = state["report"]
        routing = state.get("routing") or RoutingDecision()
        session = state.get("session")
        scoped_ctx = state.get("scoped_context") or {}

        has_conflict = bool(report.contradictions) or bool(state.get("is_contradiction_turn")) or report.withdrawn_conclusion is not None
        should_trigger = bool(
            routing.trigger_goldfish
            or routing.route == "complex"
            or routing.action_risk == "high"
            or has_conflict
        )
        if not should_trigger:
            summary = IndependentVerificationSummary(
                invoked=False,
                status="skipped",
                model=None,
                agreed=None,
                findings=["Routine/direct route with no conflicts or high-risk action; Goldfish verification skipped."],
                argon_calls_used=0,
            )
            return {"independent_verification": summary, "actions_blocked": False}

        # Build fresh read-only context strictly WITHOUT Elephant's hypothesis/summary/jira_draft
        fresh_readonly_evidence = {
            "incident_id": incident.incident_id,
            "trace_id": incident.trace_id,
            "bad_sha": incident.bad_sha,
            "user_query": state["clean_message"],
            "verified_cards": [
                {
                    "card_id": c.card_id,
                    "source_type": c.source_type.value,
                    "pointer": c.pointer,
                    "snippet": c.snippet[:200],
                    "stance": c.stance.value,
                    "evidence_level": c.verification.evidence_level.value,
                }
                for c in report.verified_cards
            ],
            "deterministic_contradictions": [
                {"kind": c.kind.value, "note": c.note}
                for c in report.contradictions
            ],
            "last_transaction": scoped_ctx.get("last_transaction"),
            "sandbox_logs": scoped_ctx.get("sandbox_logs", [])[:3],
        }

        import json as _json
        import time as _time

        t0 = _time.perf_counter()
        argon_calls_for_turn = 0
        runtime = get_ai_runtime()
        runtime_cfg = self._store.get_runtime_quota_config() if hasattr(self._store, "get_runtime_quota_config") else None
        if runtime_cfg is not None and getattr(runtime_cfg, "emergency_shutdown", False):
            summary = IndependentVerificationSummary(
                invoked=True,
                status="blocked_budget",
                model=get_pro_model(),
                agreed=False,
                findings=["Independent verification blocked by administrator emergency kill switch."],
                disagreements=["Service temporarily paused by administrator kill switch."],
                argon_calls_used=0,
                latency_ms=int((_time.perf_counter() - t0) * 1000),
            )
            self._emit(
                tenant_id,
                incident.incident_id,
                EventType.INDEPENDENT_VERIFICATION,
                incident.revision,
                summary.model_dump(mode="json"),
                turn_id=turn_id,
            )
            return {
                "independent_verification": summary,
                "actions_blocked": True,
                "abstention_reason": summary.disagreements[0],
                "session": session,
            }

        can_call_argon_model = True
        if session is not None:
            latest_sess = self._store.get_session(session.session_id) or session
            eff_argon_limit = (
                min(latest_sess.argon_calls_limit, runtime_cfg.complex_escalations_per_session_limit)
                if runtime_cfg is not None
                else latest_sess.argon_calls_limit
            )
            if runtime.status.configured:
                # Real SDK call will consume argon_calls=1 + reasoning_calls=1 inside AIRuntime;
                # only reserve tool_calls=1 here to avoid double-billing the escalation slot.
                try:
                    updated_sess = self._store.consume_session_quota(
                        session.session_id,
                        tool_calls=1,
                        for_verification=True,
                    )
                    session = updated_sess
                except StoreNotFoundError:
                    pass
                except StoreQuotaError as exc:
                    summary = IndependentVerificationSummary(
                        invoked=True,
                        status="blocked_budget",
                        model=get_pro_model(),
                        agreed=False,
                        findings=[f"Independent verification blocked by session budget: {exc}"],
                        disagreements=[str(exc)],
                        argon_calls_used=0,
                        latency_ms=int((_time.perf_counter() - t0) * 1000),
                    )
                    self._emit(
                        tenant_id,
                        incident.incident_id,
                        EventType.INDEPENDENT_VERIFICATION,
                        incident.revision,
                        summary.model_dump(mode="json"),
                        turn_id=turn_id,
                    )
                    return {
                        "independent_verification": summary,
                        "actions_blocked": True,
                        "abstention_reason": summary.disagreements[0],
                        "session": session,
                    }
                if latest_sess.argon_calls_used >= eff_argon_limit:
                    can_call_argon_model = False
            else:
                try:
                    updated_sess = self._store.consume_session_quota(
                        session.session_id,
                        tool_calls=1,
                        argon_calls=1,
                        for_verification=True,
                    )
                    session = updated_sess
                    argon_calls_for_turn += 1
                except StoreNotFoundError:
                    pass
                except StoreQuotaError as exc:
                    summary = IndependentVerificationSummary(
                        invoked=True,
                        status="blocked_budget",
                        model=get_pro_model(),
                        agreed=False,
                        findings=[f"Independent verification blocked by session budget: {exc}"],
                        disagreements=[str(exc)],
                        argon_calls_used=0,
                        latency_ms=int((_time.perf_counter() - t0) * 1000),
                    )
                    self._emit(
                        tenant_id,
                        incident.incident_id,
                        EventType.INDEPENDENT_VERIFICATION,
                        incident.revision,
                        summary.model_dump(mode="json"),
                        turn_id=turn_id,
                    )
                    return {
                        "independent_verification": summary,
                        "actions_blocked": True,
                        "abstention_reason": summary.disagreements[0],
                        "session": session,
                    }

        # Step A: Fresh Goldfish assessment (model if configured and within Argon cap, else deterministic card audit)
        elephant_culprits = set(incident.culprit_files or (report.probable_root_cause.culprit_files if report.probable_root_cause else []))
        verified_code_paths = {
            str(c.pointer.get("path"))
            for c in report.verified_cards
            if c.source_type == SourceType.CODE and c.pointer.get("path")
        }
        findings: list[str] = []
        disagreements: list[str] = []
        goldfish_culprits: set[str] = set()

        if runtime.status.configured and can_call_argon_model:
            try:
                from google.genai import types  # type: ignore[import]

                raw_gf = await runtime.generate_json(
                    model=get_pro_model(),
                    prompt=(
                        "You are Goldfish, an independent read-only verifier. You have NO access to prior hypotheses.\n"
                        "Given ONLY these verified cards and telemetry, return JSON:\n"
                        '{"culprit_files": ["..."], "findings": ["..."], "requires_clarification": false, "question": null}\n\n'
                        f"{_json.dumps(fresh_readonly_evidence, default=str)[:8000]}"
                    ),
                    config=types.GenerateContentConfig(response_mime_type="application/json", temperature=0.0),
                    operation="goldfish_independent_verification",
                )
                if raw_gf:
                    argon_calls_for_turn += 1
                    gf_data = _json.loads(re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_gf.strip()))
                    goldfish_culprits = {str(p) for p in (gf_data.get("culprit_files") or []) if p}
                    findings.extend(str(f) for f in (gf_data.get("findings") or [])[:4])
            except Exception as exc:
                findings.append(f"Goldfish model check fell back to deterministic card audit ({type(exc).__name__}).")

        if not goldfish_culprits:
            # Deterministic fresh read-only card analysis (without reading Elephant's hypothesis)
            non_context_code = {
                str(c.pointer.get("path"))
                for c in report.verified_cards
                if c.source_type == SourceType.CODE and c.pointer.get("path") and c.stance.value != "context"
            }
            goldfish_culprits = non_context_code or verified_code_paths
            if not goldfish_culprits and incident.last_transaction and incident.last_transaction.get("culprit_file"):
                goldfish_culprits = {str(incident.last_transaction["culprit_file"])}
            findings.append(
                f"Fresh read-only audit inspected {len(report.verified_cards)} verified cards; "
                f"derived culprit set: {sorted(goldfish_culprits) or ['none']}."
            )

        # Challenge check (max 1 challenge + 1 bounded correction)
        challenge_triggered = False
        if report.trust.policy_action in {PolicyAction.ABSTAIN, PolicyAction.ESCALATE_SECURITY}:
            disagreements.append(f"Policy action {report.trust.policy_action.value} blocks action execution.")
        elif elephant_culprits and goldfish_culprits and not (elephant_culprits & goldfish_culprits):
            challenge_triggered = True
            disagreements.append(
                f"Challenge: Elephant culprits {sorted(elephant_culprits)} do not intersect Goldfish culprits {sorted(goldfish_culprits)}."
            )
        elif not report.verified_cards and routing.action_risk == "high":
            challenge_triggered = True
            disagreements.append("Challenge: High-risk action requested with zero verified evidence cards.")

        resolved_by_correction = False
        if challenge_triggered:
            # 1 bounded correction attempt (consuming 2nd Argon call if available)
            can_correct = True
            if session is not None:
                try:
                    session = self._store.consume_session_quota(
                        session.session_id,
                        tool_calls=1,
                        argon_calls=1,
                        for_verification=True,
                    )
                    argon_calls_for_turn += 1
                except StoreNotFoundError:
                    pass
                except StoreQuotaError:
                    can_correct = False
                    disagreements.append("Argon verification budget exhausted during bounded correction.")

            if can_correct:
                # Reconcile against verified code cards + deterministic sandbox culprit
                norm_elephant = {Path(p).name for p in elephant_culprits}
                norm_goldfish = {Path(p).name for p in goldfish_culprits}
                if norm_elephant & norm_goldfish:
                    resolved_by_correction = True
                    findings.append("Bounded correction aligned path basenames against verified code cards.")
                    disagreements.clear()

        agreed = len(disagreements) == 0
        if not agreed and any("budget exhausted" in d.lower() for d in disagreements):
            iv_status = "blocked_budget"
        elif agreed:
            iv_status = "agreed"
        elif not report.verified_cards:
            iv_status = "clarification_needed"
        else:
            iv_status = "disputed"

        actions_blocked = not agreed
        summary = IndependentVerificationSummary(
            invoked=True,
            status=iv_status,  # type: ignore[arg-type]
            model=get_pro_model(),
            agreed=agreed,
            findings=findings,
            disagreements=disagreements,
            clarification_question=(
                "Please supply a transaction ID, trace ID, or failing module before proposing remediation."
                if iv_status == "clarification_needed"
                else None
            ),
            argon_calls_used=argon_calls_for_turn,
            latency_ms=int((_time.perf_counter() - t0) * 1000),
        )
        self._emit(
            tenant_id,
            incident.incident_id,
            EventType.INDEPENDENT_VERIFICATION,
            incident.revision,
            summary.model_dump(mode="json"),
            turn_id=turn_id,
        )
        if not state.get("read_only"):
            self._save_checkpoint_safe(
                tenant_id,
                incident.incident_id,
                turn_id=turn_id,
                step_name="goldfish_verify",
                revision=incident.revision,
                status="running",
                payload={"independent_verification": summary.model_dump(mode="json"), "actions_blocked": actions_blocked},
            )
        return {
            "independent_verification": summary,
            "actions_blocked": actions_blocked,
            "session": session,
            **({"abstention_reason": "; ".join(disagreements)} if actions_blocked and disagreements else {}),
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
            action_kind=(
                ActionKind.COMPOSITE_REMEDIATION
                if getattr(session, "role", "guest_readonly") == "reviewer"
                else ActionKind.STAGE_FIXED_ARTIFACT
            ),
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
            # Release this turn from active set before checking whether any newer turn remains active.
            self._coordinator.finish_turn(tenant_id, incident_id, turn_rev)
            other_turn_active = self._coordinator.has_active_turn(tenant_id, incident_id)

            if state.get("cancelled"):
                latest = self._store.get_incident(tenant_id, incident_id) or state.get("incident")
                if (
                    latest is not None
                    and not state.get("read_only")
                    and not other_turn_active
                    and latest.status == IncidentStatus.INVESTIGATING
                ):
                    next_status = (
                        IncidentStatus.REOPENED
                        if latest.verified_report_ref
                        else IncidentStatus.DETECTED
                    )
                    try:
                        latest = self._store.update_incident_cas(
                            tenant_id,
                            incident_id,
                            latest.revision,
                            {"status": next_status.value},
                        )
                    except StoreConflictError:
                        latest = self._store.get_incident(tenant_id, incident_id) or latest
                    self._save_checkpoint_safe(
                        tenant_id,
                        incident_id,
                        turn_id=turn_id,
                        step_name="cancelled",
                        revision=latest.revision,
                        status="stopped",
                        payload={"reason": "turn_cancelled"},
                    )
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
                if (
                    latest is not None
                    and not state.get("read_only")
                    and not other_turn_active
                    and latest.status == IncidentStatus.INVESTIGATING
                ):
                    try:
                        latest = self._store.update_incident_cas(
                            tenant_id,
                            incident_id,
                            latest.revision,
                            {"status": IncidentStatus.FAILED.value},
                        )
                    except StoreConflictError:
                        latest = self._store.get_incident(tenant_id, incident_id) or latest
                    self._save_checkpoint_safe(
                        tenant_id,
                        incident_id,
                        turn_id=turn_id,
                        step_name="error",
                        revision=latest.revision,
                        status="failed",
                        payload={"error": str(state["error"])[:300]},
                    )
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
                return {"incident": latest, "assistant_message": str(state["error"])}
            if not state.get("read_only") and not state.get("paused") and not state.get("stopped"):
                latest = self._store.get_incident(tenant_id, incident_id) or state.get("incident")
                if latest is not None:
                    self._save_checkpoint_safe(
                        tenant_id,
                        incident_id,
                        turn_id=turn_id,
                        step_name="finalize",
                        revision=latest.revision,
                        status="completed",
                        payload={"proposal_id": state.get("proposal_id")},
                    )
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
        if req.steering_action in {"pause", "stop"}:
            self._coordinator.cancel_turn(session.tenant_id, incident_id)
        turn_rev = self._coordinator.begin_turn(session.tenant_id, incident_id)

        effective_read_only = bool(read_only or getattr(req, "read_only", False))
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
            "read_only": effective_read_only,
            "ask_only": False,
            "human_context_source": human_context_source,
            "steering_action": req.steering_action,
            "attachment_ids": list(req.attachment_ids or []),
            "cancelled": False,
            "paused": False,
            "stopped": False,
            "actions_blocked": False,
        }
        from engine.ai_runtime import bind_session_provider_budget, reset_session_provider_budget

        tok = bind_session_provider_budget(self._store, session.session_id)
        try:
            final_state: WorkflowState = await self._graph.ainvoke(initial)
        except (Exception, asyncio.CancelledError) as exc:
            self._coordinator.finish_turn(session.tenant_id, incident_id, turn_rev)
            is_cancel = isinstance(exc, asyncio.CancelledError)
            if not isinstance(exc, (StoreNotFoundError, StoreConflictError)):
                try:
                    latest_err = self._store.get_incident(session.tenant_id, incident_id)
                    if (
                        latest_err is not None
                        and latest_err.status == IncidentStatus.INVESTIGATING
                        and not self._coordinator.has_active_turn(session.tenant_id, incident_id)
                    ):
                        target_status = (
                            IncidentStatus.REOPENED.value
                            if is_cancel and latest_err.verified_report_ref
                            else (IncidentStatus.DETECTED.value if is_cancel else IncidentStatus.FAILED.value)
                        )
                        updated_err = self._store.update_incident_cas(
                            session.tenant_id,
                            incident_id,
                            latest_err.revision,
                            {"status": target_status},
                        )
                        self._save_checkpoint_safe(
                            session.tenant_id,
                            incident_id,
                            turn_id=turn_id,
                            step_name="cancelled" if is_cancel else "error",
                            revision=updated_err.revision,
                            status="cancelled" if is_cancel else "failed",
                            payload={"error": str(exc)[:300] or "cancelled"},
                        )
                        self._emit(
                            session.tenant_id,
                            incident_id,
                            EventType.TURN_CANCELLED if is_cancel else EventType.ERROR,
                            updated_err.revision,
                            {"turn_id": turn_id, "message": str(exc)[:300] or "cancelled"},
                            turn_id=turn_id,
                        )
                except Exception as cleanup_exc:
                    logger.warning("Cleanup on failed turn skipped: %s", cleanup_exc)
            raise
        finally:
            self._coordinator.finish_turn(session.tenant_id, incident_id, turn_rev)
            reset_session_provider_budget(tok)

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
            routing=final_state.get("routing"),
            independent_verification=final_state.get("independent_verification"),
            measurements=dict(final_state.get("measurements") or {}),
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
