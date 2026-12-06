"""Scoped read/propose tool registry and authenticated Streamable HTTP MCPServer."""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import json
import logging
import re
from pathlib import Path
from typing import Any, AsyncIterator, Callable, Optional

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.types import Receive, Scope, Send

from causecall.action_service import ActionService, resolve_default_sandbox_client
from causecall.auth import authenticate_request
from causecall.contracts import ActionKind, DemoSessionInfo, ProposalCreateRequest, TurnRequest
from causecall.integrations.providers import get_allowed_github_repos
from causecall.knowledge import search_runbooks as _search_runbooks
from causecall.knowledge import search_verified_summaries as _search_verified_summaries
from causecall.ports import SandboxClient, StateStore
from causecall.store import get_state_store
from causecall.workflow import CauseCallWorkflow
from engine.adapters.live_adapter import LiveGitCodeAdapter, LiveLogAdapter, ensure_live_git_repo
from engine.pii_guard import get_pii_guard
from engine.schemas import Severity

logger = logging.getLogger("causecall.tool_registry")

_REPO_ROOT = Path(__file__).resolve().parents[1]
_MCP_SESSION_VAR: contextvars.ContextVar[Optional[DemoSessionInfo]] = contextvars.ContextVar(
    "causecall_mcp_session",
    default=None,
)
_MCP_STORE_VAR: contextvars.ContextVar[Optional[StateStore]] = contextvars.ContextVar(
    "causecall_mcp_store",
    default=None,
)
_MCP_SANDBOX_VAR: contextvars.ContextVar[Optional[SandboxClient]] = contextvars.ContextVar(
    "causecall_mcp_sandbox",
    default=None,
)

# Strictly allowlisted read + propose tools (NO execute_approved or external mutation tools)
READ_PROPOSE_TOOL_NAMES: tuple[str, ...] = (
    "list_incidents",
    "get_incident",
    "query_runtime_logs",
    "get_transaction_record",
    "inspect_git_commit",
    "search_runbooks",
    "retrieve_resolution",
    "investigate_incident",
    "propose_action",
)


def _scrub_value(val: Any) -> Any:
    guard = get_pii_guard()
    if isinstance(val, str):
        return guard.scrub(val, max_chars=2000).scrubbed_text
    if isinstance(val, dict):
        return {k: _scrub_value(v) for k, v in val.items()}
    if isinstance(val, list):
        return [_scrub_value(v) for v in val[:20]]
    return val


class ToolRegistry:
    """Authoritative scoped read/propose tool executor shared by MCP and internal callers."""

    def __init__(
        self,
        *,
        store: Optional[StateStore] = None,
        sandbox_client: Optional[SandboxClient] = None,
        action_service: Optional[ActionService] = None,
        workflow: Optional[CauseCallWorkflow] = None,
    ) -> None:
        self._explicit_store = store
        self._explicit_sandbox = sandbox_client
        self._explicit_action_service = action_service
        self._explicit_workflow = workflow

    def _store(self) -> StateStore:
        return _MCP_STORE_VAR.get() or self._explicit_store or get_state_store()

    def _sandbox(self) -> Optional[SandboxClient]:
        return _MCP_SANDBOX_VAR.get() or self._explicit_sandbox or resolve_default_sandbox_client()

    def _action_service(self) -> ActionService:
        if self._explicit_action_service is not None:
            return self._explicit_action_service
        return ActionService(store=self._store(), sandbox_client=self._sandbox())

    def _workflow(self) -> CauseCallWorkflow:
        if self._explicit_workflow is not None:
            return self._explicit_workflow
        return CauseCallWorkflow(
            store=self._store(),
            action_service=self._action_service(),
            sandbox_client=self._sandbox(),
        )

    @staticmethod
    def _validate_repo(repo: str) -> str:
        clean = repo.strip()
        allowed = {"clientrepo", "transfers-demo-app"} | get_allowed_github_repos()
        if clean not in allowed:
            raise PermissionError(f"Repository '{repo}' is not allowlisted")
        return clean

    @staticmethod
    def _validate_app_path(path: str) -> str:
        norm = path.strip().replace("\\", "/")
        if norm.startswith("transfers-demo-app/"):
            norm = norm[len("transfers-demo-app/") :]
        if (
            not norm
            or norm.startswith("/")
            or ".." in norm.split("/")
            or "\x00" in norm
            or not norm.startswith("app/")
            or not re.fullmatch(r"app/[A-Za-z0-9_./-]+\.py", norm)
        ):
            raise PermissionError(f"Path '{path}' is outside allowlisted app/*.py scope")
        return norm

    def list_incidents(
        self,
        session: DemoSessionInfo,
        *,
        status: Optional[str] = None,
        limit: int = 20,
    ) -> dict[str, Any]:
        capped = max(1, min(int(limit), 20))
        items = self._store().list_incidents(session.tenant_id, status=status, limit=capped)
        return _scrub_value(
            {
                "tenant_id": session.tenant_id,
                "count": len(items),
                "incidents": [
                    {
                        "incident_id": i.incident_id,
                        "status": i.status.value,
                        "revision": i.revision,
                        "severity": i.severity.value,
                        "title": i.title,
                        "trace_id": i.trace_id,
                        "bad_sha": i.bad_sha,
                        "culprit_files": i.culprit_files,
                        "updated_at": i.updated_at,
                    }
                    for i in items
                ],
            }
        )

    def get_incident(self, session: DemoSessionInfo, *, incident_id: str) -> dict[str, Any]:
        store = self._store()
        inc = store.get_incident(session.tenant_id, incident_id)
        if inc is None:
            raise LookupError(f"Incident {incident_id} not found")
        artifacts = store.list_artifacts(session.tenant_id, incident_id)[:20]
        proposals = store.list_proposals(session.tenant_id, incident_id)[:10]
        return _scrub_value(
            {
                "incident": inc.model_dump(mode="json"),
                "artifacts": [a.model_dump(mode="json") for a in artifacts],
                "proposals": [p.model_dump(mode="json") for p in proposals],
            }
        )

    async def query_runtime_logs(
        self,
        session: DemoSessionInfo,
        *,
        trace_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        capped = max(1, min(int(limit), 20))
        effective_trace = trace_id
        if incident_id:
            inc = self._store().get_incident(session.tenant_id, incident_id)
            if inc is None:
                raise LookupError(f"Incident {incident_id} not found")
            effective_trace = effective_trace or inc.trace_id

        logs: list[dict[str, Any]] = []
        sandbox = self._sandbox()
        if sandbox is not None:
            try:
                logs = await sandbox.query_logs(
                    trace_id=effective_trace,
                    tenant_id=session.tenant_id,
                    limit=capped,
                )
            except TypeError:
                logs = await sandbox.query_logs(trace_id=effective_trace, limit=capped)
            except Exception as exc:
                logger.warning("Sandbox query_logs failed: %s", exc)
        return _scrub_value({"trace_id": effective_trace, "count": len(logs[:capped]), "logs": logs[:capped]})

    async def get_transaction_record(
        self,
        session: DemoSessionInfo,
        *,
        transfer_id: str,
        incident_id: Optional[str] = None,
    ) -> dict[str, Any]:
        if incident_id:
            inc = self._store().get_incident(session.tenant_id, incident_id)
            if inc is None:
                raise LookupError(f"Incident {incident_id} not found")
            if inc.last_transaction and inc.last_transaction.get("transfer_id") == transfer_id:
                return _scrub_value({"source": "incident_snapshot", "record": inc.last_transaction})

        # Search only within caller's tenant incidents first
        for inc in self._store().list_incidents(session.tenant_id, limit=100):
            if inc.last_transaction and inc.last_transaction.get("transfer_id") == transfer_id:
                return _scrub_value({"source": "incident_snapshot", "record": inc.last_transaction})

        sandbox = self._sandbox()
        if sandbox is not None:
            try:
                rec = await sandbox.get_transaction(transfer_id, tenant_id=session.tenant_id)
            except TypeError:
                rec = await sandbox.get_transaction(transfer_id)
            if rec is not None:
                rec_tenant = rec.get("tenant_id")
                if rec_tenant and rec_tenant != session.tenant_id:
                    raise LookupError(f"Transaction {transfer_id} not found")
                return _scrub_value({"source": "sandbox", "record": rec})

        raise LookupError(f"Transaction {transfer_id} not found")

    def inspect_git_commit(
        self,
        session: DemoSessionInfo,
        *,
        repo: str,
        path: str,
        sha: Optional[str] = None,
    ) -> dict[str, Any]:
        self._validate_repo(repo)
        norm_path = self._validate_app_path(path)
        repo_dir = ensure_live_git_repo()
        target = (repo_dir / norm_path).resolve()
        if repo_dir.resolve() not in target.parents:
            raise PermissionError("Path traversal blocked")

        if sha and not re.fullmatch(r"[0-9a-fA-F]{7,40}", sha.strip()):
            raise ValueError("Invalid git SHA format")

        adapter = LiveGitCodeAdapter()
        commits = adapter.git_log(norm_path, n=1)
        resolved_sha = sha.strip() if sha else (commits[0]["sha"] if commits else "HEAD")
        snippet = adapter.read_file(norm_path, sha=resolved_sha, line_start=1, line_end=60)
        return _scrub_value(
            {
                "repo": repo,
                "path": norm_path,
                "sha": resolved_sha,
                "snippet": snippet,
            }
        )

    def search_runbooks(self, session: DemoSessionInfo, *, query: str, limit: int = 4) -> dict[str, Any]:
        hits = _search_runbooks(query, limit=min(int(limit), 8))
        return {"count": len(hits), "hits": [h.model_dump(mode="json") for h in hits]}

    def retrieve_resolution(
        self,
        session: DemoSessionInfo,
        *,
        signature: str,
        source_revision: Optional[str] = None,
        limit: int = 3,
    ) -> dict[str, Any]:
        hits = _search_verified_summaries(
            self._store(),
            tenant_id=session.tenant_id,
            query=signature,
            source_revision=source_revision,
            limit=min(int(limit), 5),
        )
        return {
            "tenant_id": session.tenant_id,
            "requires_revalidation": True,
            "standalone_causal_proof": False,
            "count": len(hits),
            "hits": [h.model_dump(mode="json") for h in hits],
        }

    async def investigate_incident(
        self,
        session: DemoSessionInfo,
        *,
        incident_id: str,
        question: str,
    ) -> dict[str, Any]:
        if session.role != "reviewer" or "incidents:write" not in set(session.scopes or []):
            raise PermissionError("Reviewer role with incidents:write scope required for investigate_incident")
        store = self._store()
        inc = store.get_incident(session.tenant_id, incident_id)
        if inc is None:
            raise LookupError(f"Incident {incident_id} not found")
        store.consume_session_quota(session.session_id, turns=1)
        turn = await self._workflow().run_turn(
            session=session,
            incident_id=incident_id,
            req=TurnRequest(
                message=question,
                client_request_id=f"mcp-inv-{session.session_id[:8]}",
                modality="text",
            ),
            auto_propose=False,
            read_only=True,
        )
        return _scrub_value(turn.model_dump(mode="json"))

    def propose_action(
        self,
        session: DemoSessionInfo,
        *,
        incident_id: str,
        action_kind: str,
        severity: str,
        assignee: str,
        title: str,
        description: str,
        target_repo: str,
        target_jira_project: str,
        expected_incident_revision: int,
    ) -> dict[str, Any]:
        if session.role != "reviewer":
            raise PermissionError("Reviewer role required to draft an action proposal")
        req = ProposalCreateRequest(
            action_kind=ActionKind(action_kind),
            severity=Severity(severity),
            assignee=assignee,
            title=title,
            description=description,
            target_repo=target_repo,
            target_jira_project=target_jira_project,
            expected_incident_revision=expected_incident_revision,
        )
        prop = self._action_service().propose(session=session, incident_id=incident_id, req=req)
        return prop.model_dump(mode="json")


def _current_mcp_session() -> DemoSessionInfo:
    session = _MCP_SESSION_VAR.get()
    if session is None:
        raise PermissionError("Authenticated CauseCall session required for MCP tool invocation")
    return session


def build_mcp_server(registry: Optional[ToolRegistry] = None) -> MCPServer:
    """Create the official MCPServer exposing ONLY scoped read and draft-propose tools."""
    reg = registry or ToolRegistry()
    mcp = MCPServer(
        name="CauseCall",
        instructions=(
            "CauseCall scoped incident evidence and draft-proposal tools. "
            "Execution of external actions is strictly forbidden over MCP and requires "
            "out-of-band human challenge confirmation."
        ),
    )

    @mcp.tool(name="list_incidents", description="List incidents strictly scoped to caller tenant.")
    def list_incidents(status: Optional[str] = None, limit: int = 20) -> dict[str, Any]:
        return reg.list_incidents(_current_mcp_session(), status=status, limit=limit)

    @mcp.tool(name="get_incident", description="Get scoped incident record, artifacts, and proposals.")
    def get_incident(incident_id: str) -> dict[str, Any]:
        return reg.get_incident(_current_mcp_session(), incident_id=incident_id)

    @mcp.tool(name="query_runtime_logs", description="Query bounded redacted runtime logs for trace or incident.")
    async def query_runtime_logs(
        trace_id: Optional[str] = None,
        incident_id: Optional[str] = None,
        limit: int = 10,
    ) -> dict[str, Any]:
        return await reg.query_runtime_logs(
            _current_mcp_session(), trace_id=trace_id, incident_id=incident_id, limit=limit
        )

    @mcp.tool(name="get_transaction_record", description="Get bounded redacted sandbox transaction record.")
    async def get_transaction_record(transfer_id: str, incident_id: Optional[str] = None) -> dict[str, Any]:
        return await reg.get_transaction_record(
            _current_mcp_session(), transfer_id=transfer_id, incident_id=incident_id
        )

    @mcp.tool(name="inspect_git_commit", description="Inspect allowlisted app/*.py source code at pinned SHA.")
    def inspect_git_commit(repo: str, path: str, sha: Optional[str] = None) -> dict[str, Any]:
        return reg.inspect_git_commit(_current_mcp_session(), repo=repo, path=path, sha=sha)

    @mcp.tool(name="search_runbooks", description="Search bounded English operational runbooks.")
    def search_runbooks(query: str, limit: int = 4) -> dict[str, Any]:
        return reg.search_runbooks(_current_mcp_session(), query=query, limit=limit)

    @mcp.tool(name="retrieve_resolution", description="Retrieve tenant-scoped prior verified summary (requires revalidation).")
    def retrieve_resolution(
        signature: str,
        source_revision: Optional[str] = None,
        limit: int = 3,
    ) -> dict[str, Any]:
        return reg.retrieve_resolution(
            _current_mcp_session(),
            signature=signature,
            source_revision=source_revision,
            limit=limit,
        )

    @mcp.tool(name="investigate_incident", description="Run read-only neuro-symbolic verification on a scoped incident.")
    async def investigate_incident(incident_id: str, question: str) -> dict[str, Any]:
        return await reg.investigate_incident(
            _current_mcp_session(), incident_id=incident_id, question=question
        )

    @mcp.tool(name="propose_action", description="Create a draft action proposal requiring human challenge approval (never executes).")
    def propose_action(
        incident_id: str,
        action_kind: str,
        severity: str,
        assignee: str,
        title: str,
        description: str,
        target_repo: str,
        target_jira_project: str,
        expected_incident_revision: int,
    ) -> dict[str, Any]:
        return reg.propose_action(
            _current_mcp_session(),
            incident_id=incident_id,
            action_kind=action_kind,
            severity=severity,
            assignee=assignee,
            title=title,
            description=description,
            target_repo=target_repo,
            target_jira_project=target_jira_project,
            expected_incident_revision=expected_incident_revision,
        )

    return mcp


class AuthenticatedMCPASGIApp:
    """ASGI wrapper enforcing session auth, Origin check, path normalization, and lazy session_manager lifespan."""

    def __init__(
        self,
        *,
        registry: Optional[ToolRegistry] = None,
        store_getter: Callable[[], StateStore] = get_state_store,
    ) -> None:
        self._registry = registry or ToolRegistry()
        self._store_getter = store_getter
        self._mcp: Optional[MCPServer] = None
        self._sub_app: Any = None
        self._session_manager: Any = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._runner_task: Optional[asyncio.Task[None]] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._init_lock = asyncio.Lock()

    def _build_sub_app(self) -> None:
        self._mcp = build_mcp_server(self._registry)
        self._sub_app = self._mcp.streamable_http_app(
            streamable_http_path="/",
            json_response=True,
            stateless_http=False,
            transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
        )
        self._session_manager = self._mcp._lowlevel_server._session_manager

    async def _ensure_started(self) -> None:
        current_loop = asyncio.get_running_loop()
        if (
            self._session_manager is not None
            and self._session_manager._task_group is not None
            and self._loop is current_loop
        ):
            return

        async with self._init_lock:
            if (
                self._session_manager is not None
                and self._session_manager._task_group is not None
                and self._loop is current_loop
            ):
                return

            if self._runner_task is not None and self._loop is current_loop and not self._runner_task.done():
                # Wait briefly if already booting
                pass
            else:
                self._build_sub_app()
                self._loop = current_loop
                ready_event = asyncio.Event()
                stop_event = asyncio.Event()
                self._stop_event = stop_event
                sm = self._session_manager

                async def _run_sm() -> None:
                    async with sm.run():
                        ready_event.set()
                        await stop_event.wait()

                self._runner_task = current_loop.create_task(_run_sm())
                await ready_event.wait()

    @contextlib.asynccontextmanager
    async def lifespan(self) -> AsyncIterator[None]:
        await self._ensure_started()
        try:
            yield
        finally:
            if self._stop_event is not None:
                self._stop_event.set()
            if self._runner_task is not None:
                try:
                    await asyncio.wait_for(self._runner_task, timeout=2.0)
                except Exception:
                    self._runner_task.cancel()

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "lifespan":
            await self._ensure_started()
            while True:
                msg = await receive()
                if msg["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif msg["type"] == "lifespan.shutdown":
                    if self._stop_event is not None:
                        self._stop_event.set()
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return

        if scope["type"] != "http":
            return

        request = Request(scope, receive)
        app_state = getattr(request.app, "state", None)
        resolved_store = (
            getattr(app_state, "causecall_store", None)
            or getattr(app_state, "state_store", None)
            or self._store_getter()
        )
        try:
            # Cookie-authenticated requests require CSRF on POST/DELETE; Bearer skips CSRF
            has_bearer = request.headers.get("authorization", "").lower().startswith("bearer ")
            session = authenticate_request(
                request,
                resolved_store,
                require_csrf=(not has_bearer and scope.get("method") in {"POST", "DELETE"}),
                require_reviewer=False,
            )
        except Exception as exc:
            status = int(getattr(exc, "status_code", 401))
            detail = getattr(exc, "detail", "Authentication required")
            resp = JSONResponse({"detail": detail}, status_code=status)
            await resp(scope, receive, send)
            return

        await self._ensure_started()
        normalized_scope = dict(scope)
        raw_path = str(scope.get("path") or "/")
        if raw_path in {"", "/mcp", "/mcp/"}:
            normalized_scope["path"] = "/"

        resolved_sandbox = getattr(app_state, "sandbox_client", None) or resolve_default_sandbox_client()

        token = _MCP_SESSION_VAR.set(session)
        store_tok = _MCP_STORE_VAR.set(resolved_store)
        sbx_tok = _MCP_SANDBOX_VAR.set(resolved_sandbox)
        try:
            await self._sub_app(normalized_scope, receive, send)
        finally:
            _MCP_SANDBOX_VAR.reset(sbx_tok)
            _MCP_STORE_VAR.reset(store_tok)
            _MCP_SESSION_VAR.reset(token)


_default_mcp_app: Optional[AuthenticatedMCPASGIApp] = None


def get_mcp_asgi_app() -> AuthenticatedMCPASGIApp:
    global _default_mcp_app
    if _default_mcp_app is None:
        _default_mcp_app = AuthenticatedMCPASGIApp()
    return _default_mcp_app
