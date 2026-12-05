"""HTTP client implementing causecall.ports.SandboxClient against transfers-demo-app."""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
import sys
from typing import Any, Callable, Optional

import httpx

from causecall.contracts import (
    SandboxRegressionRequest,
    SandboxRegressionResult,
    SandboxTransactionResult,
    SandboxTransferRequest,
)
from causecall.ports import SandboxClient

logger = logging.getLogger(__name__)

_REPO_ROOT = Path(__file__).resolve().parents[2]
_DEMO_APP_DIR = _REPO_ROOT / "transfers-demo-app"
_LOCAL_MODE_VALUES = {"local", "test", "dev", "development"}
_PROD_MODE_VALUES = {"live", "cloud", "production", "prod"}


class SandboxClientError(RuntimeError):
    """Raised when the isolated sandbox service is unreachable, unauthorized, or returns an invalid response."""

    def __init__(self, message: str, *, status_code: Optional[int] = None) -> None:
        super().__init__(message)
        self.status_code = status_code


def _fetch_gcp_id_token(audience: str) -> str:
    """Fetch a Google Cloud Run / OIDC identity token for the target audience."""
    try:
        import google.auth.transport.requests
        import google.oauth2.id_token
    except ImportError as exc:  # pragma: no cover - installed in runtime env
        raise SandboxClientError("google-auth is required when SANDBOX_AUDIENCE is configured") from exc

    try:
        auth_req = google.auth.transport.requests.Request()
        token = google.oauth2.id_token.fetch_id_token(auth_req, audience)
    except Exception as exc:
        raise SandboxClientError(f"Failed to acquire GCP ID token for audience '{audience}': {exc}") from exc

    if not token:
        raise SandboxClientError(f"Empty GCP ID token returned for audience '{audience}'")
    return str(token)


def _is_explicit_local_test_mode(allow_asgi_local: Optional[bool]) -> bool:
    if allow_asgi_local is False:
        return False
    mode = (
        os.environ.get("CAUSECALL_EXECUTION_MODE")
        or os.environ.get("CAUSECALL_MODE")
        or ""
    ).strip().lower()
    if mode in _PROD_MODE_VALUES and allow_asgi_local is not True:
        return False
    if allow_asgi_local is True:
        return True
    if mode in _LOCAL_MODE_VALUES:
        return True
    return os.environ.get("SANDBOX_ALLOW_ASGI_LOCAL", "").strip().lower() in ("1", "true", "yes")


def _load_local_sandbox_asgi_app() -> Any:
    if not _DEMO_APP_DIR.exists():
        raise SandboxClientError(f"transfers-demo-app directory not found at {_DEMO_APP_DIR}")
    demo_path = str(_DEMO_APP_DIR.resolve())
    if demo_path not in sys.path:
        sys.path.insert(0, demo_path)
    from app.main import app as sandbox_asgi_app

    return sandbox_asgi_app


class HttpSandboxClient(SandboxClient):
    """Asynchronous HTTP client communicating with the isolated transfers-demo-app service."""

    def __init__(
        self,
        base_url: Optional[str] = None,
        *,
        audience: Optional[str] = None,
        shared_secret: Optional[str] = None,
        timeout: Optional[float] = None,
        allow_asgi_local: Optional[bool] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        id_token_provider: Optional[Callable[[str], str]] = None,
    ) -> None:
        raw_url = base_url if base_url is not None else os.environ.get("SANDBOX_URL", "")
        self._base_url = raw_url.strip().rstrip("/")
        self._audience = (
            audience if audience is not None else os.environ.get("SANDBOX_AUDIENCE", "")
        ).strip()
        self._shared_secret = (
            shared_secret if shared_secret is not None else os.environ.get("SANDBOX_SHARED_SECRET", "")
        ).strip()
        self._timeout = float(
            timeout if timeout is not None else os.environ.get("SANDBOX_HTTP_TIMEOUT", "30.0")
        )
        self._allow_asgi_local = allow_asgi_local
        self._custom_transport = transport
        self._id_token_provider = id_token_provider or _fetch_gcp_id_token

    @property
    def base_url(self) -> str:
        return self._base_url

    def _resolve_client_kwargs(self) -> tuple[str, dict[str, Any]]:
        if not self._base_url:
            raise SandboxClientError("SANDBOX_URL is not configured")

        if self._base_url.startswith("asgi://"):
            if self._base_url != "asgi://local":
                raise SandboxClientError(f"Unsupported ASGI sandbox target '{self._base_url}'; only 'asgi://local' is permitted")
            if not _is_explicit_local_test_mode(self._allow_asgi_local):
                raise SandboxClientError(
                    "asgi://local transport is restricted to explicit local/test mode"
                )
            asgi_app = _load_local_sandbox_asgi_app()
            transport = self._custom_transport or httpx.ASGITransport(app=asgi_app)
            return "http://sandbox.local", {
                "base_url": "http://sandbox.local",
                "transport": transport,
                "timeout": self._timeout,
                "follow_redirects": False,
            }

        if not self._base_url.startswith(("http://", "https://")):
            raise SandboxClientError(f"Invalid SANDBOX_URL scheme: '{self._base_url}'")

        kwargs: dict[str, Any] = {
            "base_url": self._base_url,
            "timeout": self._timeout,
            "follow_redirects": False,
        }
        if self._custom_transport is not None:
            kwargs["transport"] = self._custom_transport
        return self._base_url, kwargs

    async def _build_headers(self) -> dict[str, str]:
        headers: dict[str, str] = {"Accept": "application/json"}
        if self._shared_secret:
            headers["X-Sandbox-Secret"] = self._shared_secret
        if self._audience:
            token = await asyncio.to_thread(self._id_token_provider, self._audience)
            if not token:
                raise SandboxClientError(f"Empty ID token for audience '{self._audience}'")
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[dict[str, Any]] = None,
        params: Optional[dict[str, Any]] = None,
    ) -> httpx.Response:
        _, client_kwargs = self._resolve_client_kwargs()
        headers = await self._build_headers()
        try:
            async with httpx.AsyncClient(**client_kwargs) as client:
                return await client.request(
                    method,
                    path,
                    json=json_body,
                    params=params,
                    headers=headers,
                )
        except SandboxClientError:
            raise
        except httpx.TimeoutException as exc:
            raise SandboxClientError(f"Sandbox request {method} {path} timed out: {exc}") from exc
        except httpx.RequestError as exc:
            raise SandboxClientError(f"Sandbox service unreachable for {method} {path}: {exc}") from exc

    @staticmethod
    def _decode_json(resp: httpx.Response, context: str) -> Any:
        try:
            return resp.json()
        except Exception as exc:
            raise SandboxClientError(
                f"Invalid JSON from sandbox {context} (HTTP {resp.status_code})",
                status_code=resp.status_code,
            ) from exc

    async def health(self) -> dict[str, Any]:
        resp = await self._request("GET", "/health")
        if resp.status_code == 404:
            resp = await self._request("GET", "/healthz")
        if resp.status_code != 200:
            raise SandboxClientError(
                f"Sandbox health check failed with HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        data = self._decode_json(resp, "health")
        if not isinstance(data, dict):
            raise SandboxClientError("Sandbox health returned non-object JSON", status_code=resp.status_code)
        return data

    async def execute_transaction(self, req: SandboxTransferRequest) -> SandboxTransactionResult:
        resp = await self._request(
            "POST",
            "/api/sandbox/transactions",
            json_body=req.model_dump(exclude_none=True),
        )
        data = self._decode_json(resp, "execute_transaction")
        if (
            resp.status_code in (200, 400, 409, 422)
            and isinstance(data, dict)
            and "transfer_id" in data
            and "trace_id" in data
        ):
            return SandboxTransactionResult.model_validate(data)
        detail = data.get("detail") if isinstance(data, dict) else str(data)
        raise SandboxClientError(
            f"Sandbox transaction failed (HTTP {resp.status_code}): {detail}",
            status_code=resp.status_code,
        )

    async def query_logs(
        self,
        *,
        trace_id: Optional[str] = None,
        tenant_id: Optional[str] = None,
        limit: int = 50,
    ) -> list[dict[str, Any]]:
        params: dict[str, Any] = {"limit": limit}
        if trace_id:
            params["trace_id"] = trace_id
        if tenant_id:
            params["tenant_id"] = tenant_id
        resp = await self._request("GET", "/api/logs", params=params)
        if resp.status_code != 200:
            raise SandboxClientError(
                f"Sandbox log query failed with HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        data = self._decode_json(resp, "query_logs")
        if isinstance(data, dict) and isinstance(data.get("logs"), list):
            return [item for item in data["logs"] if isinstance(item, dict)]
        if isinstance(data, list):
            return [item for item in data if isinstance(item, dict)]
        raise SandboxClientError("Sandbox logs response had unexpected structure", status_code=resp.status_code)

    async def get_transaction(
        self,
        transfer_id: str,
        *,
        tenant_id: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        params = {"tenant_id": tenant_id} if tenant_id else None
        resp = await self._request("GET", f"/api/sandbox/transactions/{transfer_id}", params=params)
        if resp.status_code == 404:
            return None
        if resp.status_code != 200:
            raise SandboxClientError(
                f"Sandbox get_transaction failed with HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        data = self._decode_json(resp, "get_transaction")
        if not isinstance(data, dict):
            raise SandboxClientError("Sandbox transaction record had non-object JSON", status_code=resp.status_code)
        return data

    async def get_revision(
        self,
        artifact_id: Optional[str] = "bad",
        *,
        tenant_id: Optional[str] = None,
    ) -> dict[str, Any]:
        params: dict[str, Any] = {}
        if artifact_id is not None:
            params["artifact_id"] = artifact_id
        if tenant_id:
            params["tenant_id"] = tenant_id
        resp = await self._request("GET", "/api/revision", params=params or None)
        if resp.status_code != 200:
            raise SandboxClientError(
                f"Sandbox get_revision failed with HTTP {resp.status_code}",
                status_code=resp.status_code,
            )
        data = self._decode_json(resp, "get_revision")
        if not isinstance(data, dict):
            raise SandboxClientError("Sandbox revision response had non-object JSON", status_code=resp.status_code)
        return data

    async def run_regression(self, req: SandboxRegressionRequest) -> SandboxRegressionResult:
        resp = await self._request(
            "POST",
            "/api/regression/run",
            json_body=req.model_dump(exclude_none=True),
        )
        if resp.status_code != 200:
            data = None
            try:
                data = resp.json()
            except Exception:
                pass
            detail = data.get("detail") if isinstance(data, dict) else resp.text[:200]
            raise SandboxClientError(
                f"Sandbox regression run failed (HTTP {resp.status_code}): {detail}",
                status_code=resp.status_code,
            )
        data = self._decode_json(resp, "run_regression")
        return SandboxRegressionResult.model_validate(data)

    async def stage_artifact(
        self,
        artifact_id: str,
        operation_id: str,
        *,
        tenant_id: Optional[str] = None,
        staged_modules: Optional[list[str]] = None,
        artifact_digest: Optional[str] = None,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"artifact_id": artifact_id, "operation_id": operation_id}
        if tenant_id:
            body["tenant_id"] = tenant_id
        if staged_modules is not None:
            body["staged_modules"] = list(staged_modules)
        if artifact_digest:
            body["artifact_digest"] = str(artifact_digest)
        resp = await self._request(
            "POST",
            "/api/artifacts/stage",
            json_body=body,
        )
        if resp.status_code != 200:
            data = None
            try:
                data = resp.json()
            except Exception:
                pass
            detail = data.get("detail") if isinstance(data, dict) else resp.text[:200]
            raise SandboxClientError(
                f"Sandbox stage_artifact failed (HTTP {resp.status_code}): {detail}",
                status_code=resp.status_code,
            )
        data = self._decode_json(resp, "stage_artifact")
        if not isinstance(data, dict):
            raise SandboxClientError("Sandbox stage_artifact returned non-object JSON", status_code=resp.status_code)
        return data


def get_sandbox_client(
    *,
    base_url: Optional[str] = None,
    audience: Optional[str] = None,
    shared_secret: Optional[str] = None,
    allow_asgi_local: Optional[bool] = None,
    transport: Optional[httpx.AsyncBaseTransport] = None,
) -> HttpSandboxClient:
    """Create a configured HttpSandboxClient instance."""
    return HttpSandboxClient(
        base_url=base_url,
        audience=audience,
        shared_secret=shared_secret,
        allow_asgi_local=allow_asgi_local,
        transport=transport,
    )
