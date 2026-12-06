"""
api/connectors.py
-----------------
Live operational data connector endpoints.

GET /api/connectors/live/github/{owner}/{repo}  — open issues/PRs
GET /api/connectors/live/osv/{ecosystem}/{pkg}  — CVE vulnerabilities
POST /api/connectors/live/url                   — SSRF-validated status pull
"""

from __future__ import annotations

import logging
import os
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from api.ratelimit import limiter
from causecall.auth import authenticate_request
from causecall.store import get_state_store
from engine.live_connectors import ConnectorError, pull_github_issues, pull_live_status, pull_osv_cves

logger = logging.getLogger("causecall.api.connectors")

router = APIRouter(prefix="/api/connectors/live", tags=["connectors"])


class UrlPullRequest(BaseModel):
    url: str


@router.get("/github/{owner}/{repo}")
@limiter.limit("30/minute")
async def get_github_issues(
    request: Request,
    owner: str,
    repo: str,
) -> list[dict[str, Any]]:
    """Return up to 5 open issues/PRs from a public GitHub repository."""
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, store, require_csrf=False, require_reviewer=False)
    try:
        return pull_github_issues(f"{owner}/{repo}")
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("GitHub connector error: %s", exc)
        raise HTTPException(status_code=502, detail="GitHub fetch failed")


@router.get("/osv/{ecosystem}/{package}")
@limiter.limit("30/minute")
async def get_osv_cves(
    request: Request,
    ecosystem: str,
    package: str,
) -> list[dict[str, Any]]:
    """Return known CVEs for a package from OSV.dev."""
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, store, require_csrf=False, require_reviewer=False)
    try:
        return pull_osv_cves(package, ecosystem)
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("OSV connector error: %s", exc)
        raise HTTPException(status_code=502, detail="OSV fetch failed")


@router.post("/url")
@limiter.limit("20/minute")
async def pull_url_status(
    request: Request,
    body: UrlPullRequest,
) -> dict[str, Any]:
    """
    Pull a live HTTPS status/health URL (SSRF-validated).

    Returns status_code, body preview, and fetched_at_utc.
    Rejects non-HTTPS, localhost, private IPs, and cloud metadata endpoints.
    """
    try:
        if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
            store = getattr(request.app.state, "causecall_store", None) or get_state_store()
            authenticate_request(request, store, require_csrf=True, require_reviewer=True)
        return pull_live_status(body.url)
    except ConnectorError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    except Exception as exc:
        logger.error("URL pull error: %s", exc)
        raise HTTPException(status_code=502, detail="URL pull failed")
