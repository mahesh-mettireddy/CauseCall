"""
engine/live_connectors.py
--------------------------
SSRF-hardened live operational data connectors.

Three zero-API-key data pullers with:
  - Strict URL validation (blocks localhost, RFC1918, metadata IPs)
  - 5 s request timeout
  - 60 s in-memory TTL cache per (function, args) key
  - Structured output with clickable source_url + fetched_at_utc
"""

from __future__ import annotations

import ipaddress
import logging
import socket
import threading
import time
import urllib.parse
from dataclasses import dataclass, field
from typing import Any

import httpx

logger = logging.getLogger("triagepilot.live_connectors")

__all__ = [
    "ConnectorError",
    "pull_github_issues",
    "pull_osv_cves",
    "pull_live_status",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
_REQUEST_TIMEOUT = 5.0   # seconds
_CACHE_TTL = 60.0        # seconds

# RFC1918 + loopback + link-local + metadata networks to block
_BLOCKED_NETWORKS = [
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),    # link-local / AWS metadata
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),           # IPv6 ULA
]
_BLOCKED_HOSTNAMES = {
    "localhost",
    "metadata.google.internal",
    "metadata.google",
    "169.254.169.254",
}


class ConnectorError(ValueError):
    """Raised when a connector request is blocked or fails."""


# ---------------------------------------------------------------------------
# SSRF URL validator
# ---------------------------------------------------------------------------
def _validate_url(url: str) -> str:
    """
    Return *url* unchanged if safe, otherwise raise :class:`ConnectorError`.

    Checks:
      1. Must be HTTPS.
      2. Hostname must not be in the blocked set.
      3. All resolved IPs must not be in blocked networks.
    """
    parsed = urllib.parse.urlparse(url)

    if parsed.scheme.lower() != "https":
        raise ConnectorError(f"SSRF block: only HTTPS URLs are permitted (got scheme={parsed.scheme!r})")

    hostname = parsed.hostname or ""
    if not hostname:
        raise ConnectorError("SSRF block: empty hostname")

    hostname_lower = hostname.lower().strip("[]")  # strip IPv6 brackets
    if hostname_lower in _BLOCKED_HOSTNAMES:
        raise ConnectorError(f"SSRF block: hostname {hostname_lower!r} is not permitted")

    # Resolve and check each IP address
    try:
        infos = socket.getaddrinfo(hostname_lower, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ConnectorError(f"SSRF block: cannot resolve hostname {hostname_lower!r}")

    for info in infos:
        try:
            ip = ipaddress.ip_address(info[4][0])
        except ValueError:
            continue
        if ip.is_loopback or ip.is_link_local or ip.is_private:
            raise ConnectorError(f"SSRF block: IP {ip} is a private/loopback address")
        for net in _BLOCKED_NETWORKS:
            if ip in net:
                raise ConnectorError(f"SSRF block: IP {ip} is in blocked network {net}")

    return url


# ---------------------------------------------------------------------------
# Simple TTL cache
# ---------------------------------------------------------------------------
@dataclass
class _CacheEntry:
    value: Any
    expires_at: float


_cache: dict[str, _CacheEntry] = {}
_cache_lock = threading.Lock()


def _cache_get(key: str) -> Any | None:
    with _cache_lock:
        entry = _cache.get(key)
        if entry and time.monotonic() < entry.expires_at:
            return entry.value
        if entry:
            del _cache[key]
    return None


def _cache_set(key: str, value: Any, ttl: float = _CACHE_TTL) -> None:
    with _cache_lock:
        _cache[key] = _CacheEntry(value=value, expires_at=time.monotonic() + ttl)


# ---------------------------------------------------------------------------
# Shared HTTP helper
# ---------------------------------------------------------------------------
def _get_json(url: str, headers: dict[str, str] | None = None) -> Any:
    """Validate URL for SSRF, fetch JSON, return parsed object."""
    _validate_url(url)
    resp = httpx.get(
        url,
        headers={"Accept": "application/json", **(headers or {})},
        timeout=_REQUEST_TIMEOUT,
        follow_redirects=False,  # don't follow to private hosts
    )
    resp.raise_for_status()
    return resp.json()


# ---------------------------------------------------------------------------
# Public connectors
# ---------------------------------------------------------------------------
def pull_github_issues(owner_repo: str) -> list[dict[str, Any]]:
    """
    Pull the 5 most recent open GitHub issues/PRs for *owner_repo*.

    Parameters
    ----------
    owner_repo : str
        ``"owner/repo"`` format, e.g. ``"fastapi/fastapi"``.

    Returns
    -------
    list of dicts with keys: title, number, state, source_url, fetched_at_utc
    """
    # Validate owner_repo shape (simple guard)
    parts = owner_repo.strip("/").split("/")
    if len(parts) != 2 or not all(p.strip() for p in parts):
        raise ConnectorError(f"Invalid owner/repo format: {owner_repo!r}")

    cache_key = f"github_issues:{owner_repo}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached  # type: ignore[return-value]

    url = f"https://api.github.com/repos/{parts[0]}/{parts[1]}/issues?per_page=5&state=open"
    try:
        data = _get_json(url, headers={"X-GitHub-Api-Version": "2022-11-28"})
    except ConnectorError:
        raise
    except Exception as exc:
        raise ConnectorError(f"GitHub issues fetch failed: {exc}") from exc

    fetched_at = _utc_now()
    result = [
        {
            "title": item.get("title", ""),
            "number": item.get("number"),
            "state": item.get("state", ""),
            "labels": [lb.get("name", "") for lb in item.get("labels", [])],
            "source_url": item.get("html_url", ""),
            "fetched_at_utc": fetched_at,
        }
        for item in (data if isinstance(data, list) else [])
    ]
    _cache_set(cache_key, result)
    logger.info("pull_github_issues: fetched %d issues for %s", len(result), owner_repo)
    return result


def pull_osv_cves(package: str, ecosystem: str = "PyPI") -> list[dict[str, Any]]:
    """
    Query OSV.dev for known vulnerabilities in *package* on *ecosystem*.

    Parameters
    ----------
    package   : Package name, e.g. ``"requests"``.
    ecosystem : Package ecosystem, e.g. ``"PyPI"``, ``"npm"``, ``"Go"``.

    Returns
    -------
    list of dicts with keys: id, summary, severity, source_url, fetched_at_utc
    """
    cache_key = f"osv:{ecosystem}:{package}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached  # type: ignore[return-value]

    url = "https://api.osv.dev/v1/query"
    _validate_url(url)

    try:
        resp = httpx.post(
            url,
            json={"package": {"name": package, "ecosystem": ecosystem}},
            headers={"Content-Type": "application/json"},
            timeout=_REQUEST_TIMEOUT,
            follow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
    except ConnectorError:
        raise
    except Exception as exc:
        raise ConnectorError(f"OSV CVE fetch failed: {exc}") from exc

    fetched_at = _utc_now()
    vulns = data.get("vulns", [])
    result = [
        {
            "id": v.get("id", ""),
            "summary": v.get("summary", ""),
            "severity": _osv_severity(v),
            "source_url": f"https://osv.dev/vulnerability/{v.get('id', '')}",
            "fetched_at_utc": fetched_at,
        }
        for v in vulns[:10]  # cap at 10
    ]
    _cache_set(cache_key, result)
    logger.info("pull_osv_cves: fetched %d CVEs for %s/%s", len(result), ecosystem, package)
    return result


def pull_live_status(url: str) -> dict[str, Any]:
    """
    Pull and return a live public HTTPS JSON/status page.

    The URL is SSRF-validated before the request.  Returns a dict with
    ``ok``, ``status_code``, ``body_preview``, ``source_url``, and
    ``fetched_at_utc``.
    """
    cache_key = f"live_status:{url}"
    cached = _cache_get(cache_key)
    if cached is not None:
        return cached  # type: ignore[return-value]

    # Will raise ConnectorError if SSRF check fails
    _validate_url(url)

    fetched_at = _utc_now()
    try:
        resp = httpx.get(
            url,
            timeout=_REQUEST_TIMEOUT,
            follow_redirects=False,
            headers={"Accept": "application/json, text/plain, */*"},
        )
        body = resp.text[:2000]
        result: dict[str, Any] = {
            "ok": resp.is_success,
            "status_code": resp.status_code,
            "body_preview": body,
            "source_url": url,
            "fetched_at_utc": fetched_at,
        }
    except ConnectorError:
        raise
    except Exception as exc:
        result = {
            "ok": False,
            "status_code": 0,
            "body_preview": str(exc)[:200],
            "source_url": url,
            "fetched_at_utc": fetched_at,
            "error": str(exc)[:200],
        }

    _cache_set(cache_key, result)
    return result


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def _utc_now() -> str:
    import datetime
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def _osv_severity(vuln: dict[str, Any]) -> str:
    for sev in vuln.get("severity", []):
        return sev.get("score", sev.get("type", "UNKNOWN"))
    database_specific = vuln.get("database_specific", {})
    return database_specific.get("severity", "UNKNOWN")
