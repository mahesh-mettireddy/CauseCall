"""Authentication, signed demo sessions, CSRF, strict Origin, and tenant scope."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from fastapi import HTTPException, Request, Response

from causecall.contracts import DemoSessionCreateRequest, DemoSessionInfo
from causecall.ports import StateStore

logger = logging.getLogger("causecall.auth")

SESSION_COOKIE_NAME = "causecall_session"
CSRF_HEADER_NAME = "X-CSRF-Token"
SESSION_TOKEN_HEADER = "X-CauseCall-Session-Token"

_EPHEMERAL_SECRET: Optional[str] = None


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _b64url_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64url_decode(data: str) -> bytes:
    pad = "=" * (-len(data) % 4)
    return base64.urlsafe_b64decode((data + pad).encode("ascii"))


def get_session_secret() -> str:
    """Return HMAC signing key from env; fail closed outside local mode if unset."""
    global _EPHEMERAL_SECRET
    configured = os.getenv("CAUSECALL_SESSION_SECRET", "").strip()
    if configured:
        return configured
    mode = os.getenv("CAUSECALL_MODE", "local").strip().lower()
    if mode != "local":
        raise RuntimeError("CAUSECALL_SESSION_SECRET must be explicitly configured outside local mode")
    if _EPHEMERAL_SECRET is None:
        _EPHEMERAL_SECRET = secrets.token_urlsafe(32)
    return _EPHEMERAL_SECRET


def get_allowed_origins() -> list[str]:
    """Parse and validate strict CORS/Origin allowlist (wildcard '*' forbidden)."""
    raw = (
        os.getenv("CAUSECALL_CORS_ORIGINS")
        or os.getenv("TRIAGEPILOT_CORS_ORIGINS")
        or "http://localhost:5173,http://localhost:8080,http://127.0.0.1:5173,http://127.0.0.1:8080"
    )
    origins = [o.strip().rstrip("/").lower() for o in raw.split(",") if o.strip()]
    if "*" in origins:
        raise RuntimeError("CAUSECALL_CORS_ORIGINS must not contain '*' when credentialed sessions are enabled")
    return origins


def _is_same_origin(normalized_origin: str, request_like: Any) -> bool:
    """Return True when Origin matches the request's own HTTP/HTTPS scheme and Host header."""
    headers = getattr(request_like, "headers", None)
    url = getattr(request_like, "url", None)
    if headers is None or url is None:
        return False
    host = (headers.get("host") or "").strip().lower()
    if not host or "," in host or any(ch.isspace() for ch in host):
        return False
    raw_scheme = (getattr(url, "scheme", "") or "").strip().lower()
    if raw_scheme in ("https", "wss"):
        scheme = "https"
    elif raw_scheme in ("http", "ws"):
        scheme = "http"
    else:
        return False
    return normalized_origin == f"{scheme}://{host}"


_LOOPBACK_ORIGIN_RX = re.compile(r"^https?://(?:localhost|127\.0\.0\.1)(?::\d{1,5})?$")


def _is_allowed_loopback_proxy_origin(normalized_origin: str) -> bool:
    if os.getenv("CAUSECALL_ALLOW_LOOPBACK_PROXY", "").strip().lower() not in {"1", "true", "yes"}:
        return False
    return bool(_LOOPBACK_ORIGIN_RX.fullmatch(normalized_origin))


def validate_origin(request: Request) -> None:
    """Enforce strict Origin allowlist (or exact same-origin) when Origin header is present."""
    origin = request.headers.get("origin")
    if not origin:
        return
    normalized = origin.strip().rstrip("/").lower()
    allowed = get_allowed_origins()
    if normalized not in allowed and not _is_same_origin(normalized, request) and not _is_allowed_loopback_proxy_origin(normalized):
        logger.warning("Blocked request from disallowed origin: %s", normalized)
        raise HTTPException(status_code=403, detail="Origin not allowed")


def validate_websocket_origin(origin: Optional[str], websocket: Any = None) -> bool:
    """Validate required WebSocket Origin header against CAUSECALL_CORS_ORIGINS or same-origin."""
    if not origin or not origin.strip():
        return False
    normalized = origin.strip().rstrip("/").lower()
    allowed = get_allowed_origins()
    if normalized in allowed or _is_allowed_loopback_proxy_origin(normalized):
        return True
    return websocket is not None and _is_same_origin(normalized, websocket)


def sign_session_token(session: DemoSessionInfo) -> str:
    """Create an HMAC-SHA256 signed compact token for cookies and Bearer headers."""
    try:
        exp_dt = datetime.fromisoformat(session.expires_at.replace("Z", "+00:00"))
        exp_ts = int(exp_dt.timestamp())
    except ValueError:
        exp_ts = int(time.time()) + 7200

    payload = {
        "sid": session.session_id,
        "tid": session.tenant_id,
        "aid": session.actor_id,
        "role": session.role,
        "exp": exp_ts,
    }
    payload_bytes = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    payload_b64 = _b64url_encode(payload_bytes)
    sig = hmac.new(
        get_session_secret().encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{payload_b64}.{_b64url_encode(sig)}"


def verify_session_token(token: str) -> dict[str, Any]:
    """Verify HMAC signature and expiry of a session token; raise 401 on failure."""
    if not token or "." not in token:
        raise HTTPException(status_code=401, detail="Invalid session token format")
    parts = token.split(".", 1)
    if len(parts) != 2 or not parts[0] or not parts[1]:
        raise HTTPException(status_code=401, detail="Invalid session token format")
    payload_b64, sig_b64 = parts
    expected_sig = hmac.new(
        get_session_secret().encode("utf-8"),
        payload_b64.encode("ascii"),
        hashlib.sha256,
    ).digest()
    try:
        actual_sig = _b64url_decode(sig_b64)
    except Exception:
        raise HTTPException(status_code=401, detail="Malformed session signature")
    if not hmac.compare_digest(actual_sig, expected_sig):
        raise HTTPException(status_code=401, detail="Invalid session signature")
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=401, detail="Malformed session payload")
    if not isinstance(payload, dict) or not payload.get("sid") or not payload.get("tid"):
        raise HTTPException(status_code=401, detail="Incomplete session claims")
    exp_ts = int(payload.get("exp", 0) or 0)
    if exp_ts <= int(time.time()):
        raise HTTPException(status_code=401, detail="Session token expired")
    return payload


def create_demo_session(
    req: DemoSessionCreateRequest,
    store: StateStore,
) -> tuple[DemoSessionInfo, str]:
    """Issue a bounded synthetic-tenant demo session and signed token."""
    configured_code = os.getenv("CAUSECALL_REVIEWER_ACCESS_CODE", "").strip()
    supplied_code = (req.access_code or "").strip()
    valid_code = bool(configured_code) and hmac.compare_digest(supplied_code, configured_code)
    is_local = os.getenv("CAUSECALL_MODE", "local").strip().lower() == "local"

    # Public sandbox mode ("visitor") always receives an isolated synthetic tenant with bounded
    # quotas and sandbox-only mutation rights, without requiring a reviewer access code.
    # Privileged "reviewer" mode requires valid CAUSECALL_REVIEWER_ACCESS_CODE outside local mode.
    if req.mode == "reviewer" and ((is_local and not configured_code) or valid_code):
        role: str = "reviewer"
        scopes = [
            "incidents:read",
            "incidents:write",
            "sandbox:read",
            "sandbox:write",
            "proposals:create",
            "proposals:decide",
            "operations:read",
            "verify:run",
            "mcp:call",
            "voice:live",
            "external:write",
        ]
    elif req.mode == "visitor":
        role = "visitor"
        scopes = [
            "incidents:read",
            "incidents:write",
            "sandbox:read",
            "sandbox:write",
            "proposals:create",
            "proposals:decide",
            "operations:read",
            "verify:run",
            "mcp:call",
            "voice:live",
        ]
    else:
        role = "guest_readonly"
        scopes = ["incidents:read", "sandbox:read", "operations:read", "mcp:read"]

    ttl_seconds = max(30, int(os.getenv("CAUSECALL_SESSION_TTL_SECONDS", "1800")))
    idle_seconds = max(15, int(os.getenv("CAUSECALL_SESSION_IDLE_SECONDS", "600")))
    effective_idle = min(ttl_seconds, idle_seconds)
    is_interactive = role in ("reviewer", "visitor")
    runtime_cfg = store.get_runtime_quota_config() if hasattr(store, "get_runtime_quota_config") else None
    turns_quota = (runtime_cfg.turns_per_session_limit if runtime_cfg is not None else max(1, int(os.getenv("DEMO_QUOTA_TURNS", "40")))) if is_interactive else 0
    voice_quota = (runtime_cfg.voice_seconds_per_session_limit if runtime_cfg is not None else max(0, int(os.getenv("DEMO_QUOTA_VOICE_SECONDS", "300")))) if is_interactive else 0
    tool_calls_limit = max(1, int(os.getenv("CAUSECALL_MAX_TOOL_CALLS", "30")))
    verification_reserved = max(0, min(tool_calls_limit, int(os.getenv("CAUSECALL_VERIFICATION_CALLS_RESERVED", "5"))))
    reasoning_limit = runtime_cfg.reasoning_attempts_per_session_limit if runtime_cfg is not None else max(0, int(os.getenv("CAUSECALL_MAX_REASONING_ATTEMPTS", "5")))
    argon_limit = runtime_cfg.complex_escalations_per_session_limit if runtime_cfg is not None else max(0, int(os.getenv("CAUSECALL_MAX_ARGON_CALLS", "1")))

    now = _utc_now()
    clean_label = re.sub(r"[^a-zA-Z0-9_-]", "", req.reviewer_label or "visitor")[:24] or "visitor"
    session = DemoSessionInfo(
        session_id=f"ses-{secrets.token_hex(8)}",
        tenant_id=f"ten-{secrets.token_hex(6)}",
        actor_id=f"act-{clean_label}-{secrets.token_hex(4)}",
        role=role,  # type: ignore[arg-type]
        scopes=scopes,
        csrf_token=secrets.token_urlsafe(24),
        expires_at=(now + timedelta(seconds=ttl_seconds)).isoformat().replace("+00:00", "Z"),
        idle_expires_at=(now + timedelta(seconds=effective_idle)).isoformat().replace("+00:00", "Z"),
        quota_turns_remaining=turns_quota,
        quota_voice_seconds_remaining=voice_quota,
        turns_used=0,
        voice_seconds_used=0,
        tool_calls_used=0,
        tool_calls_limit=tool_calls_limit,
        verification_calls_reserved=verification_reserved,
        reasoning_calls_used=0,
        reasoning_calls_limit=reasoning_limit,
        argon_calls_used=0,
        argon_calls_limit=argon_limit,
        attachments_count=0,
        attachments_total_bytes=0,
    )
    store.create_session(session)
    token = sign_session_token(session)
    return session, token


def set_session_cookie(
    response: Response,
    session: DemoSessionInfo,
    token: str,
    request: Optional[Request] = None,
) -> None:
    """Attach signed HttpOnly SameSite=Lax cookie and token header to response."""
    ttl_seconds = max(30, int(os.getenv("CAUSECALL_SESSION_TTL_SECONDS", "1800")))
    is_https = False
    if request is not None:
        forwarded_proto = request.headers.get("x-forwarded-proto", "").lower()
        is_https = request.url.scheme == "https" or forwarded_proto == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=token,
        httponly=True,
        samesite="lax",
        secure=is_https,
        max_age=ttl_seconds,
        path="/",
    )
    response.headers[SESSION_TOKEN_HEADER] = token


def _extract_token(request: Request) -> tuple[Optional[str], bool]:
    """Extract signed session token from Bearer, custom header, or HttpOnly cookie."""
    auth_header = request.headers.get("authorization", "")
    if auth_header.lower().startswith("bearer "):
        token = auth_header[7:].strip()
        if token:
            return token, SESSION_COOKIE_NAME in request.cookies

    header_token = request.headers.get(SESSION_TOKEN_HEADER, "").strip()
    if header_token:
        return header_token, SESSION_COOKIE_NAME in request.cookies

    cookie_token = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if cookie_token:
        return cookie_token, True

    return None, False


def authenticate_token(token: str, store: StateStore) -> DemoSessionInfo:
    """Verify a raw signed session token against signature, expiry, idle expiry, and durable store."""
    claims = verify_session_token(token)
    if hasattr(store, "get_runtime_quota_config"):
        try:
            cfg = store.get_runtime_quota_config()
            if getattr(cfg, "emergency_shutdown", False):
                raise HTTPException(
                    status_code=503,
                    detail="Service temporarily paused by administrator kill switch.",
                )
        except HTTPException:
            raise
        except Exception:
            pass
    session = store.get_session(str(claims["sid"]))
    if session is None:
        raise HTTPException(status_code=401, detail="Session not found or invalidated")
    if session.tenant_id != claims["tid"]:
        raise HTTPException(status_code=401, detail="Session tenant mismatch")
    now = _utc_now()
    try:
        exp_dt = datetime.fromisoformat(session.expires_at.replace("Z", "+00:00"))
        if exp_dt <= now:
            raise HTTPException(status_code=401, detail="Session expired")
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid session expiration")
    if session.idle_expires_at:
        try:
            idle_dt = datetime.fromisoformat(session.idle_expires_at.replace("Z", "+00:00"))
            if idle_dt <= now:
                active_work = False
                try:
                    from causecall.workflow import get_turn_coordinator

                    if get_turn_coordinator().has_active_tenant_turn(session.tenant_id):
                        active_work = True
                except Exception:
                    pass
                if not active_work:
                    leases = getattr(store, "_voice_leases", None)
                    if isinstance(leases, dict) and session.session_id in leases:
                        active_work = True
                if not active_work:
                    raise HTTPException(status_code=401, detail="Session expired due to inactivity")
        except HTTPException:
            raise
        except ValueError:
            raise HTTPException(status_code=401, detail="Invalid session idle expiration")
        idle_seconds = max(15, int(os.getenv("CAUSECALL_SESSION_IDLE_SECONDS", "600")))
        new_idle_dt = min(exp_dt, now + timedelta(seconds=idle_seconds))
        new_idle_iso = new_idle_dt.isoformat().replace("+00:00", "Z")
        if hasattr(store, "touch_session"):
            try:
                touched = store.touch_session(session.session_id, new_idle_iso)  # type: ignore[attr-defined]
                if touched is not None:
                    session = touched
            except Exception:
                pass
    return session


def renew_demo_session(
    request: Request,
    store: StateStore,
) -> tuple[DemoSessionInfo, str]:
    """Extend idle expiry (bounded by absolute expires_at) for a valid signed session without changing tenant."""
    session = authenticate_request(request, store, require_csrf=True, require_reviewer=False)
    now = _utc_now()
    try:
        exp_dt = datetime.fromisoformat(session.expires_at.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(status_code=401, detail="Invalid session expiration")
    if exp_dt <= now:
        raise HTTPException(status_code=401, detail="Session absolute lifetime expired; start a new session")
    idle_seconds = max(15, int(os.getenv("CAUSECALL_SESSION_IDLE_SECONDS", "600")))
    new_idle_dt = min(exp_dt, now + timedelta(seconds=idle_seconds))
    new_idle_iso = new_idle_dt.isoformat().replace("+00:00", "Z")
    if hasattr(store, "touch_session"):
        touched = store.touch_session(session.session_id, new_idle_iso)  # type: ignore[attr-defined]
        if touched is not None:
            session = touched
        else:
            session = session.model_copy(update={"idle_expires_at": new_idle_iso})
    else:
        session = session.model_copy(update={"idle_expires_at": new_idle_iso})
    token = sign_session_token(session)
    return session, token


def authenticate_request(
    request: Request,
    store: StateStore,
    *,
    require_csrf: bool = False,
    require_reviewer: bool = False,
) -> DemoSessionInfo:
    """Validate Origin, signed session credential, optional CSRF, and role scope."""
    validate_origin(request)
    token, has_cookie = _extract_token(request)
    if not token:
        raise HTTPException(status_code=401, detail="Authentication required; create a demo session first")

    session = authenticate_token(token, store)

    csrf_header = request.headers.get(CSRF_HEADER_NAME)
    if (require_csrf and has_cookie) or (csrf_header is not None and require_csrf):
        if not csrf_header or not hmac.compare_digest(csrf_header.strip(), session.csrf_token):
            raise HTTPException(status_code=403, detail="Missing or invalid CSRF token")

    if require_reviewer and session.role not in ("reviewer", "visitor"):
        raise HTTPException(
            status_code=403,
            detail="Interactive Visitor or Reviewer session required; guest_readonly sessions cannot mutate state",
        )

    return session


def require_external_reviewer(session: DemoSessionInfo) -> None:
    """Enforce privileged reviewer role for external GitHub/Jira write operations."""
    if session.role != "reviewer":
        raise HTTPException(
            status_code=403,
            detail="Reviewer privileges required for external GitHub/Jira mutations",
        )


def require_admin_token(request: Request) -> str:
    """Enforce dedicated administrator Bearer / header token (never accessible to public visitors)."""
    expected = (os.getenv("CAUSECALL_ADMIN_TOKEN") or os.getenv("CAUSECALL_A2A_TOKEN") or "").strip()
    if not expected:
        raise HTTPException(status_code=403, detail="Administrator token is not configured")
    header_tok = (request.headers.get("x-causecall-admin-token") or "").strip()
    auth_header = (request.headers.get("authorization") or "").strip()
    bearer_tok = auth_header[7:].strip() if auth_header.lower().startswith("bearer ") else ""
    supplied = header_tok or bearer_tok
    if not supplied or not hmac.compare_digest(supplied, expected):
        raise HTTPException(status_code=401, detail="Valid administrator token required")
    return "admin_token"


def authenticate_optional(request: Request, store: StateStore) -> Optional[DemoSessionInfo]:
    """Authenticate if session credentials are present; return None if absent."""
    token, _ = _extract_token(request)
    if not token:
        return None
    return authenticate_token(token, store)


def enforce_tenant_param(session: DemoSessionInfo, supplied_tenant_id: Optional[str]) -> str:
    """Reject cross-tenant overrides and return the authoritative session tenant_id."""
    if supplied_tenant_id and supplied_tenant_id.strip() != session.tenant_id:
        raise HTTPException(status_code=403, detail="Cross-tenant access denied")
    return session.tenant_id


def require_resource_tenant(session: DemoSessionInfo, resource_tenant_id: Optional[str]) -> None:
    """Raise 404/403 when a resource does not belong to the session's tenant."""
    if not resource_tenant_id or resource_tenant_id != session.tenant_id:
        raise HTTPException(status_code=404, detail="Resource not found")
