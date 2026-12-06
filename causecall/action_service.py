"""Canonical action proposal, single-use challenge approval, execution ledger, and closure gate."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import logging
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional

from causecall.contracts import (
    ActionKind,
    ArtifactKind,
    DemoSessionInfo,
    EffectStatus,
    EventType,
    IncidentRecord,
    IncidentStatus,
    OperationRecord,
    OperationStatus,
    ProposalCreateRequest,
    ProposalDecisionRequest,
    ProposalRecord,
    ReceiptRecord,
    SandboxRegressionRequest,
    SandboxRegressionResult,
    SandboxTransferRequest,
    TypedArtifact,
    VerifyCloseRequest,
    canonical_json_dumps,
    compute_canonical_action_hash,
)
from causecall.integrations.providers import (
    BlockedUnconfiguredError,
    GitHubProvider,
    JiraProvider,
    ProviderError,
    ProviderResult,
    ProviderUncertainError,
    get_allowed_github_repos,
    get_allowed_jira_projects,
)
from causecall.knowledge import index_verified_summary
from causecall.ports import SandboxClient, StateStore
from causecall.store import (
    StoreConflictError,
    StoreNotFoundError,
    StoreValidationError,
    build_readback_text,
    compute_challenge_hash,
    effects_for_action_kind,
    validate_confirmation_phrase,
)
from engine.pii_guard import get_pii_guard
from engine.schemas import PolicyAction

logger = logging.getLogger("causecall.action_service")

from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_FIXED_ARTIFACT_SOURCE_MAP: dict[str, tuple[str, str]] = {
    "cutoff.py": ("transfers-demo-app/artifacts/fixed/cutoff.py", "transfers-demo-app/app/transfers/cutoff.py"),
    "daily_limit.py": ("transfers-demo-app/artifacts/fixed/daily_limit.py", "transfers-demo-app/app/limits/daily_limit.py"),
    "calculator.py": ("transfers-demo-app/artifacts/fixed/calculator.py", "transfers-demo-app/app/fees/calculator.py"),
    "idempotency.py": ("transfers-demo-app/artifacts/fixed/idempotency.py", "transfers-demo-app/app/transfers/idempotency.py"),
    "sms.py": ("transfers-demo-app/artifacts/fixed/sms.py", "transfers-demo-app/app/notifications/sms.py"),
}


def _load_reviewed_fixed_files() -> dict[str, str]:
    files: dict[str, str] = {}
    for _, (src_rel, target_rel) in _FIXED_ARTIFACT_SOURCE_MAP.items():
        src_path = _REPO_ROOT / src_rel
        if src_path.is_file():
            files[target_rel] = src_path.read_text(encoding="utf-8")
    return files


# Reviewed, AST-safe remediation source files loaded directly from transfers-demo-app/artifacts/fixed/.
_REVIEWED_FIXED_FILES: dict[str, str] = _load_reviewed_fixed_files()


class ActionGateError(Exception):
    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _utc_now_iso() -> str:
    return _utc_now().isoformat().replace("+00:00", "Z")


def resolve_default_sandbox_client() -> Optional[SandboxClient]:
    """Lazily resolve Workstream A's SandboxClient if available."""
    for module_name in ("causecall.integrations.sandbox_client", "causecall.sandbox_client"):
        try:
            mod = importlib.import_module(module_name)
            factory = getattr(mod, "get_sandbox_client", None)
            if callable(factory):
                return factory()
            cls = getattr(mod, "HttpSandboxClient", None)
            if cls is not None:
                return cls()
        except ImportError:
            continue
        except Exception as exc:
            logger.warning("Failed initializing %s: %s", module_name, exc)
    return None


class ActionService:
    """Authoritative governance controller for proposals, CAS approval, execution, and closure."""

    def __init__(
        self,
        *,
        store: StateStore,
        sandbox_client: Optional[SandboxClient] = None,
        github_provider: Optional[GitHubProvider] = None,
        jira_provider: Optional[JiraProvider] = None,
        proposal_ttl_seconds: int = 900,
        event_publisher: Optional[Callable[[str, Any], None]] = None,
    ) -> None:
        self._store = store
        self._sandbox_client = sandbox_client
        self._github = github_provider or GitHubProvider()
        self._jira = jira_provider or JiraProvider()
        self._ttl_seconds = max(30, proposal_ttl_seconds)
        self._event_publisher = event_publisher
        self._exec_locks: dict[str, asyncio.Lock] = {}

    def _get_sandbox(self) -> SandboxClient:
        client = self._sandbox_client or resolve_default_sandbox_client()
        if client is None:
            raise ActionGateError(503, "SandboxClient is not configured or unavailable")
        return client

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

    def _resolve_reviewed_patch_binding(
        self,
        incident: IncidentRecord,
        req: ProposalCreateRequest,
    ) -> tuple[dict[str, str], dict[str, str], str, list[str]]:
        """
        Resolve and verify the exact reviewed patch content and SHA-256 digests
        bound into the proposal canonical payload.
        """
        reviewed = _load_reviewed_fixed_files()
        selected: dict[str, str] = {}

        if req.reviewed_patch_files:
            for raw_path, supplied_content in req.reviewed_patch_files.items():
                norm = raw_path.strip().replace("\\", "/")
                fname = Path(norm).name
                target_rel = (
                    _FIXED_ARTIFACT_SOURCE_MAP[fname][1]
                    if fname in _FIXED_ARTIFACT_SOURCE_MAP
                    else norm
                )
                if target_rel not in reviewed:
                    raise ActionGateError(
                        403,
                        f"Patch file '{raw_path}' is outside reviewed remediation artifacts",
                    )
                expected_norm = reviewed[target_rel].replace("\r\n", "\n")
                supplied_norm = supplied_content.replace("\r\n", "\n")
                if supplied_norm != expected_norm:
                    raise ActionGateError(
                        409,
                        f"Patch content for '{target_rel}' does not match reviewed fixed artifact",
                    )
                selected[target_rel] = reviewed[target_rel]
        else:
            for fpath in incident.culprit_files:
                norm = fpath.strip().replace("\\", "/")
                fname = Path(norm).name
                if fname in _FIXED_ARTIFACT_SOURCE_MAP:
                    target_rel = _FIXED_ARTIFACT_SOURCE_MAP[fname][1]
                    if target_rel in reviewed:
                        selected[target_rel] = reviewed[target_rel]
                elif norm in reviewed:
                    selected[norm] = reviewed[norm]

        if req.action_kind == ActionKind.CREATE_REMEDIATION_PR and not selected:
            raise ActionGateError(
                409,
                f"No reviewed fixed remediation artifact matches culprit_files={incident.culprit_files}; refusing fallback PR",
            )

        patch_digests: dict[str, str] = {
            path: hashlib.sha256(content.replace("\r\n", "\n").encode("utf-8")).hexdigest()
            for path, content in sorted(selected.items())
        }
        artifact_digest = hashlib.sha256(
            canonical_json_dumps(patch_digests).encode("utf-8")
        ).hexdigest()
        if req.artifact_digest and req.artifact_digest.strip().lower() != artifact_digest:
            raise ActionGateError(
                409,
                "Supplied artifact_digest does not match reviewed patch content digest",
            )
        staged_modules = sorted(Path(p).name for p in selected.keys())
        return selected, patch_digests, artifact_digest, staged_modules

    def _select_reviewed_file_changes(self, incident: IncidentRecord) -> dict[str, str]:
        reviewed = _load_reviewed_fixed_files()
        changes: dict[str, str] = {}
        for fpath in incident.culprit_files:
            norm = fpath.strip().replace("\\", "/")
            fname = Path(norm).name
            if fname in _FIXED_ARTIFACT_SOURCE_MAP:
                target_rel = _FIXED_ARTIFACT_SOURCE_MAP[fname][1]
                if target_rel in reviewed:
                    changes[target_rel] = reviewed[target_rel]
            elif norm in reviewed:
                changes[norm] = reviewed[norm]
        if not changes:
            raise ActionGateError(
                409,
                f"No reviewed fixed remediation artifact matches culprit_files={incident.culprit_files}; refusing fallback PR",
            )
        return changes

    def propose(
        self,
        *,
        session: DemoSessionInfo,
        incident_id: str,
        req: ProposalCreateRequest,
        turn_id: Optional[str] = None,
    ) -> ProposalRecord:
        """Create a canonical, challenge-bound, TTL-bounded action proposal (never executes)."""
        if session.role not in ("reviewer", "visitor"):
            raise ActionGateError(403, "Guest read-only sessions cannot propose mutating actions")
        if session.role != "reviewer" and req.action_kind != ActionKind.STAGE_FIXED_ARTIFACT:
            raise ActionGateError(
                403,
                "External GitHub/Jira mutations require reviewer privileges; visitor sessions may stage isolated sandbox fixes only.",
            )
        incident = self._store.get_incident(session.tenant_id, incident_id)
        if incident is None:
            raise StoreNotFoundError(f"Incident {incident_id} not found")

        if incident.revision != req.expected_incident_revision:
            raise StoreConflictError(
                f"Incident revision mismatch: expected {req.expected_incident_revision}, actual {incident.revision}"
            )

        if incident.policy_action in {PolicyAction.ABSTAIN, PolicyAction.ESCALATE_SECURITY}:
            raise ActionGateError(
                409,
                f"Cannot propose mutating action while policy action is {incident.policy_action.value}",
            )
        if not incident.verified_report_ref or incident.status in {
            IncidentStatus.DETECTED,
            IncidentStatus.INVESTIGATING,
            IncidentStatus.NEEDS_EVIDENCE,
        }:
            raise ActionGateError(
                409,
                f"Incident {incident_id} does not have a verified root cause (status={incident.status.value})",
            )

        target_repo = req.target_repo.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", target_repo):
            raise StoreValidationError(f"Invalid target_repo '{target_repo}'")
        allowed_repos = get_allowed_github_repos()
        if allowed_repos and target_repo not in allowed_repos:
            raise ActionGateError(403, f"Repository '{target_repo}' is not in configured allowlist")

        target_jira = req.target_jira_project.strip().upper()
        if not re.fullmatch(r"[A-Z0-9_]{1,32}", target_jira):
            raise StoreValidationError(f"Invalid target_jira_project '{target_jira}'")
        allowed_jira = get_allowed_jira_projects()
        if allowed_jira and target_jira not in allowed_jira:
            raise ActionGateError(403, f"Jira project '{target_jira}' is not in configured allowlist")

        guard = get_pii_guard()
        clean_title = guard.scrub(req.title.strip(), max_chars=200).scrubbed_text
        clean_desc = guard.scrub(req.description.strip(), max_chars=2000).scrubbed_text
        clean_assignee = guard.scrub(req.assignee.strip(), max_chars=128).scrubbed_text
        clean_team = guard.scrub(req.owner_team.strip(), max_chars=64).scrubbed_text

        reviewed_patch_files, patch_digests, artifact_digest, staged_modules = self._resolve_reviewed_patch_binding(
            incident, req
        )

        effects = list(effects_for_action_kind(req.action_kind).keys())
        canonical_payload = {
            "action_kind": req.action_kind.value,
            "artifact_digest": artifact_digest,
            "assignee": clean_assignee,
            "culprit_files": list(incident.culprit_files),
            "description": clean_desc,
            "effects": effects,
            "fixed_artifact_id": req.fixed_artifact_id,
            "incident_id": incident_id,
            "owner_team": clean_team,
            "patch_digests": patch_digests,
            "reviewed_patch_files": reviewed_patch_files,
            "severity": req.severity.value,
            "staged_modules": staged_modules,
            "target_jira_project": target_jira,
            "target_repo": target_repo,
            "title": clean_title,
        }
        now = _utc_now()
        now_iso = now.isoformat().replace("+00:00", "Z")
        expires_at = (now + timedelta(seconds=self._ttl_seconds)).isoformat().replace("+00:00", "Z")
        proposal_id = f"PROP-{uuid.uuid4().hex[:10]}"

        def _build_proposal_and_artifacts(updated_inc: IncidentRecord, action_rev: int) -> tuple[ProposalRecord, list[TypedArtifact]]:
            ev_ref = updated_inc.verified_report_ref or f"rev:{updated_inc.revision}"
            c_hash = compute_canonical_action_hash(
                tenant_id=session.tenant_id,
                actor_id=session.actor_id,
                session_id=session.session_id,
                incident_id=incident_id,
                incident_revision=updated_inc.revision,
                action_revision=action_rev,
                evidence_ref=ev_ref,
                action_kind=req.action_kind.value,
                canonical_payload=canonical_payload,
                expires_at=expires_at,
            )
            chg_id = f"CHG-{secrets.token_hex(6)}"
            chg_hash = compute_challenge_hash(chg_id, c_hash, session.session_id)
            rb_text = build_readback_text(canonical_payload, action_rev, chg_id, incident_id)
            prop = ProposalRecord(
                proposal_id=proposal_id,
                incident_id=incident_id,
                tenant_id=session.tenant_id,
                actor_id=session.actor_id,
                session_id=session.session_id,
                incident_revision=updated_inc.revision,
                action_revision=action_rev,
                evidence_ref=ev_ref,
                action_kind=req.action_kind,
                canonical_payload=canonical_payload,
                canonical_hash=c_hash,
                challenge_id=chg_id,
                challenge_hash=chg_hash,
                readback_text=rb_text,
                expires_at=expires_at,
                status="pending",
                created_at=now_iso,
            )
            art = TypedArtifact(
                artifact_id=f"art-prop-{proposal_id}",
                kind=ArtifactKind.ACTION_PREVIEW,
                title=f"Action Proposal rev {action_rev}: {clean_title[:80]}",
                summary=rb_text,
                data={
                    "proposal_id": proposal_id,
                    "action_revision": action_rev,
                    "incident_revision": updated_inc.revision,
                    "challenge_id": chg_id,
                    "canonical_hash": c_hash,
                    "expires_at": expires_at,
                    "canonical_payload": canonical_payload,
                },
                verification_level="CHALLENGE_BOUND",
                provenance_key=f"proposal:{proposal_id}",
                revision=updated_inc.revision,
                created_at=now_iso,
            )
            return prop, [art]

        incident_updates = {
            "status": IncidentStatus.AWAITING_APPROVAL.value,
            "severity": req.severity.value,
            "owner_team": clean_team,
            "owner_assignee": clean_assignee,
        }
        if hasattr(self._store, "create_proposal_cas"):
            updated_incident, proposal, superseded_count = self._store.create_proposal_cas(  # type: ignore[attr-defined]
                tenant_id=session.tenant_id,
                incident_id=incident_id,
                expected_revision=req.expected_incident_revision,
                incident_updates=incident_updates,
                proposal_builder=_build_proposal_and_artifacts,
                supersede_reason="replaced_by_new_proposal",
            )
            if superseded_count > 0:
                self._emit(
                    session.tenant_id,
                    incident_id,
                    EventType.PROPOSAL_INVALIDATED,
                    incident.revision,
                    {"reason": "Replaced by new proposal", "count": superseded_count},
                    turn_id=turn_id,
                )
        else:
            existing_proposals = self._store.list_proposals(session.tenant_id, incident_id)
            superseded_count = self._store.supersede_pending_proposals(
                session.tenant_id, incident_id, "replaced_by_new_proposal"
            )
            if superseded_count > 0:
                self._emit(
                    session.tenant_id,
                    incident_id,
                    EventType.PROPOSAL_INVALIDATED,
                    incident.revision,
                    {"reason": "Replaced by new proposal", "count": superseded_count},
                    turn_id=turn_id,
                )
            updated_incident = self._store.update_incident_cas(
                session.tenant_id,
                incident_id,
                req.expected_incident_revision,
                incident_updates,
            )
            action_revision = max((p.action_revision for p in existing_proposals), default=0) + 1
            proposal, preview_arts = _build_proposal_and_artifacts(updated_incident, action_revision)
            self._store.create_proposal(proposal)
            self._store.save_artifacts(session.tenant_id, incident_id, preview_arts)

        self._emit(
            session.tenant_id,
            incident_id,
            EventType.PROPOSAL_READY,
            updated_incident.revision,
            proposal.model_dump(mode="json"),
            turn_id=turn_id,
        )
        self._audit(
            session.tenant_id,
            incident_id,
            "proposal_created",
            {
                "proposal_id": proposal.proposal_id,
                "action_revision": proposal.action_revision,
                "canonical_hash": proposal.canonical_hash,
                "challenge_id": proposal.challenge_id,
                "effects": effects,
            },
        )
        return proposal

    def decide(
        self,
        *,
        session: DemoSessionInfo,
        proposal_id: str,
        decision: ProposalDecisionRequest,
    ) -> tuple[ProposalRecord, Optional[OperationRecord]]:
        """Atomically process approve / edit / reject through StateStore CAS."""
        if decision.decision == "approve":
            validate_confirmation_phrase(decision.confirmation_phrase)

        now_iso = _utc_now_iso()
        proposal_out, operation = self._store.process_proposal_decision_cas(
            tenant_id=session.tenant_id,
            actor_id=session.actor_id,
            session_id=session.session_id,
            proposal_id=proposal_id,
            decision=decision,
            now_iso=now_iso,
        )
        incident = self._store.get_incident(session.tenant_id, proposal_out.incident_id)
        rev = incident.revision if incident else proposal_out.incident_revision

        self._emit(
            session.tenant_id,
            proposal_out.incident_id,
            EventType.DECISION_RECORDED,
            rev,
            {
                "proposal_id": proposal_id,
                "decision": decision.decision,
                "actor_id": session.actor_id,
                "resulting_proposal_id": proposal_out.proposal_id,
                "resulting_action_revision": proposal_out.action_revision,
            },
        )

        if decision.decision == "edit":
            self._emit(
                session.tenant_id,
                proposal_out.incident_id,
                EventType.PROPOSAL_INVALIDATED,
                rev,
                {"proposal_id": proposal_id, "reason": "edited", "superseded_by": proposal_out.proposal_id},
            )
            preview = TypedArtifact(
                artifact_id=f"art-prop-{proposal_out.proposal_id}",
                kind=ArtifactKind.ACTION_PREVIEW,
                title=f"Action Proposal rev {proposal_out.action_revision}: {proposal_out.canonical_payload.get('title', '')[:80]}",
                summary=proposal_out.readback_text,
                data={
                    "proposal_id": proposal_out.proposal_id,
                    "action_revision": proposal_out.action_revision,
                    "incident_revision": proposal_out.incident_revision,
                    "challenge_id": proposal_out.challenge_id,
                    "canonical_hash": proposal_out.canonical_hash,
                    "expires_at": proposal_out.expires_at,
                    "canonical_payload": proposal_out.canonical_payload,
                },
                verification_level="CHALLENGE_BOUND",
                provenance_key=f"proposal:{proposal_out.proposal_id}",
                revision=rev,
                created_at=now_iso,
            )
            self._store.save_artifacts(session.tenant_id, proposal_out.incident_id, [preview])
            self._emit(
                session.tenant_id,
                proposal_out.incident_id,
                EventType.PROPOSAL_READY,
                rev,
                proposal_out.model_dump(mode="json"),
            )
            self._audit(
                session.tenant_id,
                proposal_out.incident_id,
                "proposal_edited",
                {
                    "old_proposal_id": proposal_id,
                    "new_proposal_id": proposal_out.proposal_id,
                    "new_action_revision": proposal_out.action_revision,
                    "new_hash": proposal_out.canonical_hash,
                },
            )
        elif decision.decision == "reject":
            self._emit(
                session.tenant_id,
                proposal_out.incident_id,
                EventType.PROPOSAL_INVALIDATED,
                rev,
                {"proposal_id": proposal_id, "reason": decision.reason or "rejected"},
            )
            self._audit(
                session.tenant_id,
                proposal_out.incident_id,
                "proposal_rejected",
                {"proposal_id": proposal_id, "reason": decision.reason},
            )
        elif operation is not None:
            self._emit(
                session.tenant_id,
                proposal_out.incident_id,
                EventType.OPERATION_RESERVED,
                rev,
                operation.model_dump(mode="json"),
            )
            self._audit(
                session.tenant_id,
                proposal_out.incident_id,
                "operation_reserved",
                {
                    "operation_id": operation.operation_id,
                    "proposal_id": proposal_id,
                    "approval_id": operation.approval_id,
                    "request_marker": operation.request_marker,
                },
            )

        return proposal_out, operation

    async def _reconcile_effect(
        self,
        effect_key: str,
        proposal: ProposalRecord,
        operation: OperationRecord,
        effect_marker: str,
    ) -> Optional[ProviderResult]:
        payload = proposal.canonical_payload
        if effect_key == "github_issue":
            return await self._github.find_issue_by_marker(str(payload["target_repo"]), effect_marker)
        if effect_key == "jira_ticket":
            return await self._jira.find_issue_by_marker(str(payload["target_jira_project"]), effect_marker)
        if effect_key == "github_pr":
            return await self._github.find_pr_by_marker(str(payload["target_repo"]), effect_marker)
        if effect_key == "sandbox_stage":
            sandbox = self._get_sandbox()
            try:
                rev_info = await sandbox.get_revision("fixed", tenant_id=operation.tenant_id)
            except TypeError:
                rev_info = await sandbox.get_revision("fixed")
            if rev_info.get("staged_operation_id") == operation.operation_id:
                return ProviderResult(
                    provider="sandbox_stage",
                    external_id=str(rev_info.get("runtime_sha") or "fixed"),
                    external_url="/api/sandbox/artifacts",
                    verified_via_get=True,
                    raw=rev_info,
                )
            return None
        return None

    async def _execute_single_effect(
        self,
        effect_key: str,
        incident: IncidentRecord,
        proposal: ProposalRecord,
        operation: OperationRecord,
        effect_marker: str,
    ) -> ProviderResult:
        payload = proposal.canonical_payload
        title = str(payload.get("title") or incident.title)
        desc = str(payload.get("description") or incident.description)
        severity = str(payload.get("severity") or incident.severity.value)
        assignee = str(payload.get("assignee") or incident.owner_assignee or "oncall")
        labels = ["causecall", severity.lower(), incident.incident_id.lower()]

        if effect_key == "github_issue":
            body = (
                f"{desc}\n\n"
                f"- Incident: {incident.incident_id}\n"
                f"- Trace: {incident.trace_id}\n"
                f"- Deployed SHA: {incident.bad_sha}\n"
                f"- Severity: {severity}\n"
                f"- Evidence Ref: {proposal.evidence_ref}"
            )
            return await self._github.create_issue(
                repo=str(payload["target_repo"]),
                title=f"[{severity}] {title}",
                body=body,
                labels=labels,
                request_marker=effect_marker,
            )

        if effect_key == "jira_ticket":
            body = (
                f"{desc}\n\n"
                f"Incident: {incident.incident_id} | Trace: {incident.trace_id} | "
                f"Bad SHA: {incident.bad_sha} | Evidence Ref: {proposal.evidence_ref}"
            )
            return await self._jira.create_issue(
                project=str(payload["target_jira_project"]),
                summary=f"[{severity}] {title}",
                description=body,
                priority=severity,
                labels=labels,
                assignee=assignee,
                request_marker=effect_marker,
            )

        if effect_key == "github_pr":
            bound_patches = payload.get("reviewed_patch_files")
            bound_digests = payload.get("patch_digests") or {}
            if isinstance(bound_patches, dict) and bound_patches:
                file_changes: dict[str, str] = {}
                for path, content in bound_patches.items():
                    actual_digest = hashlib.sha256(
                        str(content).replace("\r\n", "\n").encode("utf-8")
                    ).hexdigest()
                    expected_digest = bound_digests.get(path)
                    if expected_digest and actual_digest != expected_digest:
                        raise ActionGateError(
                            409,
                            f"Approved patch digest mismatch for '{path}'; refusing PR execution",
                        )
                    file_changes[str(path)] = str(content)
            else:
                file_changes = self._select_reviewed_file_changes(incident)
            branch_name = f"causecall/fix-{incident.incident_id.lower()}-op-{operation.operation_id.lower()[-6:]}"
            body = (
                f"Automated remediation PR for verified incident {incident.incident_id}.\n\n"
                f"{desc}\n\n"
                f"- Bad SHA: {incident.bad_sha}\n"
                f"- Evidence Ref: {proposal.evidence_ref}\n"
                f"- Artifact Digest: {payload.get('artifact_digest', '')}\n"
                f"- Note: Opening this PR does NOT resolve the incident; fixed artifact staging and regression proof are required."
            )
            return await self._github.create_remediation_pr(
                repo=str(payload["target_repo"]),
                branch_name=branch_name,
                title=f"fix({incident.incident_id}): {title}",
                body=body,
                file_changes=file_changes,
                commit_message=f"fix: remediate {incident.incident_id} ({', '.join(file_changes.keys())})",
                request_marker=effect_marker,
            )

        if effect_key == "sandbox_stage":
            sandbox = self._get_sandbox()
            artifact_choice = str(payload.get("fixed_artifact_id") or "fixed")
            staged_modules = payload.get("staged_modules") or []
            artifact_digest = str(payload.get("artifact_digest") or "")
            try:
                stage_res = await sandbox.stage_artifact(
                    artifact_choice,
                    operation.operation_id,
                    tenant_id=incident.tenant_id,
                    staged_modules=staged_modules,
                    artifact_digest=artifact_digest,
                )
            except TypeError:
                try:
                    stage_res = await sandbox.stage_artifact(
                        artifact_choice,
                        operation.operation_id,
                        tenant_id=incident.tenant_id,
                    )
                except TypeError:
                    stage_res = await sandbox.stage_artifact(artifact_choice, operation.operation_id)
            # Mandatory GET readback verification when sandbox exposes staged_operation_id (real sandbox always does)
            try:
                rev_info = await sandbox.get_revision(artifact_choice, tenant_id=incident.tenant_id)
            except TypeError:
                rev_info = await sandbox.get_revision(artifact_choice)
            if "staged_operation_id" in rev_info and rev_info.get("staged_operation_id") != operation.operation_id:
                raise ProviderUncertainError(
                    f"Sandbox GET readback did not reflect staged operation_id {operation.operation_id}"
                )
            verified_get = (
                rev_info.get("staged_operation_id") == operation.operation_id
                if "staged_operation_id" in rev_info
                else bool(stage_res.get("ok", True))
            )
            return ProviderResult(
                provider="sandbox_stage",
                external_id=str(rev_info.get("runtime_sha") or stage_res.get("runtime_sha") or artifact_choice),
                external_url="/api/sandbox/artifacts",
                verified_via_get=verified_get,
                raw=rev_info if "staged_operation_id" in rev_info else stage_res,
            )

        raise ProviderError("UNSUPPORTED_EFFECT", f"Unknown effect '{effect_key}'")

    def _record_receipt_artifact(
        self,
        tenant_id: str,
        incident_id: str,
        revision: int,
        receipt: ReceiptRecord,
    ) -> None:
        art = TypedArtifact(
            artifact_id=f"art-rcpt-{receipt.receipt_id}",
            kind=ArtifactKind.EXTERNAL_RECEIPT,
            title=f"{receipt.provider}: {receipt.status.value} ({receipt.external_id or 'pending'})",
            summary=receipt.error or f"Verified via GET={receipt.verified_via_get} URL={receipt.external_url}",
            data=receipt.model_dump(mode="json"),
            verification_level="VERIFIED_VIA_GET" if receipt.verified_via_get else receipt.status.value,
            provenance_key=f"receipt:{receipt.effect_key}:{receipt.request_marker}",
            revision=revision,
            created_at=receipt.observed_at,
        )
        self._store.save_artifacts(tenant_id, incident_id, [art])

    async def reconcile_operation(self, tenant_id: str, operation_id: str) -> OperationRecord:
        """Pure GET marker readback reconciliation on UNKNOWN / IN_FLIGHT effects; never issues new POSTs."""
        operation = self._store.get_operation(tenant_id, operation_id)
        if operation is None:
            raise StoreNotFoundError(f"Operation {operation_id} not found")
        proposal = self._store.get_proposal(tenant_id, operation.proposal_id)
        if proposal is None or proposal.status != "approved":
            raise ActionGateError(409, f"Operation {operation_id} requires an approved proposal")
        incident = self._store.get_incident(tenant_id, operation.incident_id)
        if incident is None:
            raise StoreNotFoundError(f"Incident {operation.incident_id} not found")

        for effect_key, cur_status in list(operation.effects.items()):
            if cur_status not in {EffectStatus.UNKNOWN, EffectStatus.IN_FLIGHT}:
                continue
            effect_marker = f"{operation.request_marker}:{effect_key}"
            payload_digest = hashlib.sha256(
                canonical_json_dumps({"effect": effect_key, "canonical_hash": proposal.canonical_hash}).encode("utf-8")
            ).hexdigest()
            try:
                found = await self._reconcile_effect(effect_key, proposal, operation, effect_marker)
            except (ProviderUncertainError, ProviderError) as exc:
                err_msg = str(exc)
                rcpt = ReceiptRecord(
                    receipt_id=f"rcpt-{uuid.uuid4().hex[:10]}",
                    effect_key=effect_key,
                    provider=effect_key,  # type: ignore[arg-type]
                    external_id="unknown",
                    external_url="",
                    payload_digest=payload_digest,
                    request_marker=effect_marker,
                    observed_at=_utc_now_iso(),
                    verified_via_get=False,
                    status=EffectStatus.UNKNOWN,
                    error=err_msg,
                )
                operation = self._record_effect_cas(
                    tenant_id, operation_id, effect_key, new_status=EffectStatus.UNKNOWN, receipt=rcpt, last_error=err_msg
                )
                self._record_receipt_artifact(tenant_id, incident.incident_id, incident.revision, rcpt)
                self._emit(tenant_id, incident.incident_id, EventType.EFFECT_UNKNOWN, incident.revision, rcpt.model_dump(mode="json"))
                continue

            if found is not None:
                rcpt = ReceiptRecord(
                    receipt_id=f"rcpt-{uuid.uuid4().hex[:10]}",
                    effect_key=effect_key,
                    provider=found.provider,  # type: ignore[arg-type]
                    external_id=found.external_id,
                    external_url=found.external_url,
                    payload_digest=payload_digest,
                    request_marker=effect_marker,
                    observed_at=_utc_now_iso(),
                    verified_via_get=found.verified_via_get,
                    status=EffectStatus.VERIFIED,
                )
                operation = self._record_effect_cas(
                    tenant_id, operation_id, effect_key, new_status=EffectStatus.VERIFIED, receipt=rcpt
                )
                self._record_receipt_artifact(tenant_id, incident.incident_id, incident.revision, rcpt)
                self._emit(tenant_id, incident.incident_id, EventType.EFFECT_VERIFIED, incident.revision, rcpt.model_dump(mode="json"))
                self._audit(tenant_id, incident.incident_id, "effect_reconciled_verified", {"operation_id": operation_id, "effect_key": effect_key, "external_id": rcpt.external_id})
            else:
                # Never re-POST during reconcile on indexing lag; keep UNKNOWN explicitly
                operation = self._record_effect_cas(
                    tenant_id, operation_id, effect_key, new_status=EffectStatus.UNKNOWN, last_error="Marker not yet visible via GET readback"
                )

        self._sync_incident_after_operation(tenant_id, incident.incident_id, operation)
        return operation

    def _record_effect_cas(
        self,
        tenant_id: str,
        operation_id: str,
        effect_key: str,
        *,
        new_status: EffectStatus,
        receipt: Optional[ReceiptRecord] = None,
        last_error: Optional[str] = None,
    ) -> OperationRecord:
        if hasattr(self._store, "record_operation_effect_cas"):
            return self._store.record_operation_effect_cas(  # type: ignore[attr-defined]
                tenant_id, operation_id, effect_key, new_status=new_status, receipt=receipt, last_error=last_error
            )
        op = self._store.get_operation(tenant_id, operation_id)
        assert op is not None
        effects = dict(op.effects)
        effects[effect_key] = new_status
        receipts = list(op.receipts) + ([receipt] if receipt else [])
        statuses = set(effects.values())
        if statuses == {EffectStatus.VERIFIED}:
            op_status = OperationStatus.COMPLETED
        elif EffectStatus.VERIFIED in statuses:
            op_status = OperationStatus.PARTIAL
        elif EffectStatus.UNKNOWN in statuses:
            op_status = OperationStatus.UNKNOWN
        else:
            op_status = OperationStatus.FAILED
        updated = op.model_copy(update={"status": op_status, "effects": effects, "receipts": receipts, "last_error": last_error or op.last_error, "updated_at": _utc_now_iso()})
        return self._store.update_operation(tenant_id, updated)

    def _sync_incident_after_operation(self, tenant_id: str, incident_id: str, operation: OperationRecord) -> None:
        latest_inc = self._store.get_incident(tenant_id, incident_id)
        if not latest_inc or latest_inc.status == IncidentStatus.RESOLVED:
            return
        if operation.status == OperationStatus.COMPLETED and operation.effects.get("sandbox_stage") == EffectStatus.VERIFIED:
            updates: dict[str, Any] = {
                "status": IncidentStatus.REMEDIATION_STAGED.value,
                "active_artifact_id": "fixed",
            }
        elif operation.status == OperationStatus.FAILED:
            updates = {"status": IncidentStatus.FAILED.value}
        else:
            updates = {"status": IncidentStatus.EXECUTING.value}
        try:
            self._store.update_incident_cas(tenant_id, latest_inc.incident_id, latest_inc.revision, updates)
        except StoreConflictError:
            pass

    async def execute_operation(self, tenant_id: str, operation_id: str) -> OperationRecord:
        """Execute reserved operation OUTSIDE DB transactions with per-effect CAS claim (zero duplicate POSTs)."""
        lock_key = f"{tenant_id}:{operation_id}"
        lock = self._exec_locks.setdefault(lock_key, asyncio.Lock())
        async with lock:
            operation = self._store.get_operation(tenant_id, operation_id)
            if operation is None:
                raise StoreNotFoundError(f"Operation {operation_id} not found")
            proposal = self._store.get_proposal(tenant_id, operation.proposal_id)
            if proposal is None or proposal.status != "approved":
                raise ActionGateError(409, f"Operation {operation_id} requires an approved proposal")
            incident = self._store.get_incident(tenant_id, operation.incident_id)
            if incident is None:
                raise StoreNotFoundError(f"Incident {operation.incident_id} not found")

            # First reconcile any UNKNOWN/IN_FLIGHT effects read-only without blindly re-POSTing
            if any(st in {EffectStatus.UNKNOWN, EffectStatus.IN_FLIGHT} for st in operation.effects.values()):
                operation = await self.reconcile_operation(tenant_id, operation_id)

            for effect_key in list(operation.effects.keys()):
                if operation.effects.get(effect_key) not in {EffectStatus.PENDING, EffectStatus.FAILED}:
                    continue

                effect_marker = f"{operation.request_marker}:{effect_key}"
                payload_digest = hashlib.sha256(
                    canonical_json_dumps({"effect": effect_key, "canonical_hash": proposal.canonical_hash}).encode("utf-8")
                ).hexdigest()

                if hasattr(self._store, "claim_operation_effect_cas"):
                    claimed = self._store.claim_operation_effect_cas(  # type: ignore[attr-defined]
                        tenant_id,
                        operation_id,
                        effect_key,
                        allowed_statuses=(EffectStatus.PENDING, EffectStatus.FAILED),
                    )
                    if claimed is None:
                        operation = self._store.get_operation(tenant_id, operation_id) or operation
                        continue
                    operation = claimed
                else:
                    effects = dict(operation.effects)
                    effects[effect_key] = EffectStatus.IN_FLIGHT
                    operation = self._store.update_operation(
                        tenant_id,
                        operation.model_copy(update={"status": OperationStatus.EXECUTING, "attempts": operation.attempts + 1, "effects": effects, "updated_at": _utc_now_iso()}),
                    )

                self._emit(
                    tenant_id,
                    incident.incident_id,
                    EventType.EFFECT_PENDING,
                    incident.revision,
                    {"operation_id": operation_id, "effect_key": effect_key, "request_marker": effect_marker},
                )

                try:
                    res = await self._execute_single_effect(effect_key, incident, proposal, operation, effect_marker)
                    rcpt = ReceiptRecord(
                        receipt_id=f"rcpt-{uuid.uuid4().hex[:10]}",
                        effect_key=effect_key,
                        provider=res.provider,  # type: ignore[arg-type]
                        external_id=res.external_id,
                        external_url=res.external_url,
                        payload_digest=payload_digest,
                        request_marker=effect_marker,
                        observed_at=_utc_now_iso(),
                        verified_via_get=res.verified_via_get,
                        status=EffectStatus.VERIFIED,
                    )
                    operation = self._record_effect_cas(
                        tenant_id, operation_id, effect_key, new_status=EffectStatus.VERIFIED, receipt=rcpt
                    )
                    self._record_receipt_artifact(tenant_id, incident.incident_id, incident.revision, rcpt)
                    self._emit(tenant_id, incident.incident_id, EventType.EFFECT_VERIFIED, incident.revision, rcpt.model_dump(mode="json"))
                    self._audit(tenant_id, incident.incident_id, "effect_verified", {"operation_id": operation_id, "effect_key": effect_key, "external_id": res.external_id})
                except ProviderUncertainError as exc:
                    err_msg = str(exc)
                    rcpt = ReceiptRecord(
                        receipt_id=f"rcpt-{uuid.uuid4().hex[:10]}",
                        effect_key=effect_key,
                        provider=effect_key,  # type: ignore[arg-type]
                        external_id="unknown",
                        external_url="",
                        payload_digest=payload_digest,
                        request_marker=effect_marker,
                        observed_at=_utc_now_iso(),
                        verified_via_get=False,
                        status=EffectStatus.UNKNOWN,
                        error=err_msg,
                    )
                    operation = self._record_effect_cas(
                        tenant_id, operation_id, effect_key, new_status=EffectStatus.UNKNOWN, receipt=rcpt, last_error=err_msg
                    )
                    self._record_receipt_artifact(tenant_id, incident.incident_id, incident.revision, rcpt)
                    self._emit(tenant_id, incident.incident_id, EventType.EFFECT_UNKNOWN, incident.revision, rcpt.model_dump(mode="json"))
                    self._audit(tenant_id, incident.incident_id, "effect_unknown", {"operation_id": operation_id, "effect_key": effect_key, "error": err_msg})
                except (BlockedUnconfiguredError, ProviderError, ActionGateError, Exception) as exc:
                    err_msg = str(getattr(exc, "detail", None) or str(exc))
                    rcpt = ReceiptRecord(
                        receipt_id=f"rcpt-{uuid.uuid4().hex[:10]}",
                        effect_key=effect_key,
                        provider=effect_key,  # type: ignore[arg-type]
                        external_id="",
                        external_url="",
                        payload_digest=payload_digest,
                        request_marker=effect_marker,
                        observed_at=_utc_now_iso(),
                        verified_via_get=False,
                        status=EffectStatus.FAILED,
                        error=err_msg,
                    )
                    operation = self._record_effect_cas(
                        tenant_id, operation_id, effect_key, new_status=EffectStatus.FAILED, receipt=rcpt, last_error=err_msg
                    )
                    self._record_receipt_artifact(tenant_id, incident.incident_id, incident.revision, rcpt)
                    self._emit(tenant_id, incident.incident_id, EventType.EFFECT_FAILED, incident.revision, rcpt.model_dump(mode="json"))
                    self._audit(tenant_id, incident.incident_id, "effect_failed", {"operation_id": operation_id, "effect_key": effect_key, "error": err_msg})

            operation = self._store.get_operation(tenant_id, operation_id) or operation
            self._sync_incident_after_operation(tenant_id, incident.incident_id, operation)
            return operation

    async def verify_and_close_incident(
        self,
        *,
        session: DemoSessionInfo,
        incident_id: str,
        req: VerifyCloseRequest,
    ) -> tuple[IncidentRecord, SandboxRegressionResult]:
        """Run same-input regression on approved fixed artifact and close ONLY if all gates pass."""
        incident = self._store.get_incident(session.tenant_id, incident_id)
        if incident is None:
            raise StoreNotFoundError(f"Incident {incident_id} not found")
        if req.expected_incident_revision is not None and req.expected_incident_revision != incident.revision:
            raise StoreConflictError(
                f"Incident revision mismatch: expected {req.expected_incident_revision}, got {incident.revision}"
            )

        operation = self._store.get_operation(session.tenant_id, req.operation_id)
        if operation is None or operation.incident_id != incident_id:
            raise StoreNotFoundError(f"Operation {req.operation_id} not found for incident {incident_id}")

        proposal = self._store.get_proposal(session.tenant_id, operation.proposal_id)
        if proposal is None or proposal.status != "approved":
            raise ActionGateError(409, "Verification requires an approved proposal and operation")

        # Require all effects on the operation to be verified and completed
        if operation.status != OperationStatus.COMPLETED or any(
            st != EffectStatus.VERIFIED for st in operation.effects.values()
        ):
            raise ActionGateError(
                409,
                f"Closure blocked: operation {operation.operation_id} status is {operation.status.value} with unverified effects",
            )

        # Verify that fixed artifact staging was approved & verified (PR opened alone CANNOT close!)
        all_ops = self._store.list_operations(session.tenant_id, incident_id)
        has_verified_stage = any(
            op.status == OperationStatus.COMPLETED and op.effects.get("sandbox_stage") == EffectStatus.VERIFIED
            for op in all_ops
        )
        if not has_verified_stage:
            raise ActionGateError(
                409,
                "Closure blocked: PR opened or ticket created alone cannot resolve incident; "
                "approved fixed sandbox artifact staging is required before closure",
            )

        # Determine and validate same business input
        last_tx = incident.last_transaction or {}
        if req.baseline_input is not None:
            baseline_input = req.baseline_input.model_copy(update={"tenant_id": session.tenant_id})
            if last_tx:
                for field in ("amount_minor", "transfer_type", "tier", "clock_case", "clock_override_utc"):
                    if last_tx.get(field) is not None and getattr(baseline_input, field) != last_tx.get(field):
                        raise ActionGateError(
                            400,
                            f"Verification baseline_input.{field} does not match incident baseline transaction",
                        )
        elif last_tx:
            baseline_input = SandboxTransferRequest(
                amount_minor=int(last_tx.get("amount_minor") or 4500000),
                transfer_type=str(last_tx.get("transfer_type") or "same_day"),  # type: ignore[arg-type]
                tier=str(last_tx.get("tier") or "standard"),  # type: ignore[arg-type]
                clock_case=str(last_tx.get("clock_case") or "early_morning_ist"),  # type: ignore[arg-type]
                clock_override_utc=last_tx.get("clock_override_utc"),
                tenant_id=session.tenant_id,
            )
        else:
            raise ActionGateError(400, "baseline_input is required when incident has no recorded baseline transaction")

        fresh_key = (req.fresh_idempotency_key or f"retest-{uuid.uuid4().hex[:10]}").strip()
        if last_tx.get("idempotency_key") and fresh_key == last_tx.get("idempotency_key"):
            raise ActionGateError(400, "fresh_idempotency_key must differ from baseline transaction idempotency key")

        verifying_inc = self._store.update_incident_cas(
            session.tenant_id,
            incident_id,
            incident.revision,
            {"status": IncidentStatus.VERIFYING.value},
        )
        self._emit(
            session.tenant_id,
            incident_id,
            EventType.REGRESSION_STARTED,
            verifying_inc.revision,
            {"operation_id": operation.operation_id, "artifact_id": "fixed", "fresh_idempotency_key": fresh_key},
        )

        sandbox = self._get_sandbox()
        reg_result = await sandbox.run_regression(
            SandboxRegressionRequest(
                incident_id=incident_id,
                operation_id=operation.operation_id,
                artifact_id="fixed",
                baseline_input=baseline_input,
                fresh_idempotency_key=fresh_key,
            )
        )
        self._store.save_verification(session.tenant_id, incident_id, reg_result)

        reg_artifact = TypedArtifact(
            artifact_id=f"art-reg-{uuid.uuid4().hex[:8]}",
            kind=ArtifactKind.REGRESSION_RESULT,
            title=f"Regression {'PASSED' if reg_result.passed else 'FAILED'} ({reg_result.artifact_id} @ {reg_result.runtime_sha[:8]})",
            summary=reg_result.pytest_summary,
            data=reg_result.model_dump(mode="json"),
            verification_level="CAUSE_REPRODUCED" if reg_result.passed else "FAILED",
            provenance_key=f"regression:{reg_result.trace_id}",
            revision=verifying_inc.revision,
            created_at=reg_result.verified_at,
        )
        self._store.save_artifacts(session.tenant_id, incident_id, [reg_artifact])
        self._emit(
            session.tenant_id,
            incident_id,
            EventType.REGRESSION_COMPLETED,
            verifying_inc.revision,
            reg_result.model_dump(mode="json"),
        )

        proof_passed = (
            bool(reg_result.passed)
            and bool(reg_result.pytest_passed)
            and bool(reg_result.same_input_verified)
            and reg_result.artifact_id == "fixed"
            and bool((reg_result.after_outcome or {}).get("ok"))
        )
        if not proof_passed:
            self._store.update_incident_cas(
                session.tenant_id,
                incident_id,
                verifying_inc.revision,
                {"status": IncidentStatus.FAILED.value},
            )
            self._audit(
                session.tenant_id,
                incident_id,
                "closure_blocked_regression_failed",
                {
                    "operation_id": operation.operation_id,
                    "passed": reg_result.passed,
                    "pytest_passed": reg_result.pytest_passed,
                    "same_input_verified": reg_result.same_input_verified,
                    "summary": reg_result.pytest_summary,
                },
            )
            raise ActionGateError(
                409,
                f"Closure blocked: fixed sandbox regression did not pass ({reg_result.pytest_summary})",
            )

        resolved_at = _utc_now_iso()
        resolved_inc = self._store.update_incident_cas(
            session.tenant_id,
            incident_id,
            verifying_inc.revision,
            {
                "status": IncidentStatus.RESOLVED.value,
                "fixed_sha": reg_result.runtime_sha,
                "active_artifact_id": "fixed",
                "resolved_at": resolved_at,
            },
        )
        self._emit(
            session.tenant_id,
            incident_id,
            EventType.INCIDENT_RESOLVED,
            resolved_inc.revision,
            {
                "incident_id": incident_id,
                "fixed_sha": reg_result.runtime_sha,
                "trace_id": reg_result.trace_id,
                "operation_id": operation.operation_id,
                "resolved_at": resolved_at,
            },
        )
        self._audit(
            session.tenant_id,
            incident_id,
            "incident_resolved",
            {
                "operation_id": operation.operation_id,
                "fixed_sha": reg_result.runtime_sha,
                "trace_id": reg_result.trace_id,
                "pytest_summary": reg_result.pytest_summary,
            },
        )
        index_verified_summary(
            self._store,
            tenant_id=session.tenant_id,
            incident_id=incident_id,
            source_revision=reg_result.runtime_sha,
            signature=resolved_inc.signature,
            summary_text=f"{resolved_inc.title}: {resolved_inc.description} (verified on {reg_result.runtime_sha[:8]})",
            culprit_files=resolved_inc.culprit_files,
            verified_at=resolved_at,
        )
        return resolved_inc, reg_result
