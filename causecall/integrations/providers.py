"""Real GitHub and Jira REST providers with GET readback and marker reconciliation.

Never falls back to local JSON ledgers as remote success: when credentials are
absent, providers fail honestly with BlockedUnconfiguredError (BLOCKED_UNCONFIGURED).
"""

from __future__ import annotations

import base64
import ipaddress
import logging
import os
import re
from typing import Any, Optional
from urllib.parse import quote, urlparse

import httpx
from pydantic import BaseModel, Field

from engine.pii_guard import get_pii_guard

logger = logging.getLogger("causecall.integrations.providers")

_ALLOWLISTED_REMEDIATION_PATHS = {
    "transfers-demo-app/app/transfers/cutoff.py",
    "transfers-demo-app/app/transfers/idempotency.py",
    "transfers-demo-app/app/limits/daily_limit.py",
    "transfers-demo-app/app/fees/calculator.py",
    "transfers-demo-app/app/notifications/sms.py",
    "app/transfers/cutoff.py",
    "app/transfers/idempotency.py",
    "app/limits/daily_limit.py",
    "app/fees/calculator.py",
    "app/notifications/sms.py",
}


class ProviderError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        retryable: bool = False,
        uncertain: bool = False,
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.uncertain = uncertain


class BlockedUnconfiguredError(ProviderError):
    def __init__(self, message: str) -> None:
        super().__init__("BLOCKED_UNCONFIGURED", message, retryable=False, uncertain=False)


class ProviderUncertainError(ProviderError):
    def __init__(self, message: str) -> None:
        super().__init__("PROVIDER_UNKNOWN", message, retryable=True, uncertain=True)


class ProviderResult(BaseModel):
    provider: str
    external_id: str
    external_url: str
    verified_via_get: bool = False
    raw: dict[str, Any] = Field(default_factory=dict)


def _sanitize_marker_label(request_marker: str) -> str:
    clean = re.sub(r"[^a-zA-Z0-9_-]", "-", request_marker).strip("-")
    return f"cc-marker-{clean[:48]}"


def _validate_safe_https_url(url: str) -> str:
    parsed = urlparse(url.strip())
    if parsed.scheme != "https" or not parsed.netloc:
        raise ProviderError("POLICY_REJECTED", "Provider URL must be a valid https:// URL")
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "::1"} or host.endswith(".internal") or host.endswith(".local"):
        raise ProviderError("POLICY_REJECTED", f"Blocked internal provider host '{host}'")
    try:
        ip = ipaddress.ip_address(host)
        if ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved:
            raise ProviderError("POLICY_REJECTED", f"Blocked private/link-local IP '{host}'")
    except ValueError:
        pass
    return url.strip().rstrip("/")


def get_allowed_github_repos() -> set[str]:
    repos: set[str] = set()
    for env_var in ("GITHUB_SANDBOX_REPO", "GITHUB_REPO", "CAUSECALL_ALLOWED_GITHUB_REPOS"):
        raw = os.getenv(env_var, "").strip()
        if raw:
            for item in raw.split(","):
                cleaned = item.strip()
                if cleaned and "/" in cleaned:
                    repos.add(cleaned)
    return repos


def get_allowed_jira_projects() -> set[str]:
    projects: set[str] = set()
    for env_var in ("JIRA_PROJECT", "CAUSECALL_ALLOWED_JIRA_PROJECTS"):
        raw = os.getenv(env_var, "").strip()
        if raw:
            for item in raw.split(","):
                cleaned = item.strip().upper()
                if cleaned:
                    projects.add(cleaned)
    return projects


def get_integrations_status() -> dict[str, Any]:
    """Return honest credential/allowlist status without exposing secrets."""
    gh_token = bool(os.getenv("GITHUB_TOKEN", "").strip())
    gh_repos = sorted(get_allowed_github_repos())
    jira_url = os.getenv("JIRA_BASE_URL", "").strip()
    jira_proj = os.getenv("JIRA_PROJECT", "").strip()
    jira_email = bool(os.getenv("JIRA_EMAIL", "").strip())
    jira_token = bool(os.getenv("JIRA_API_TOKEN", "").strip())
    jira_ok = bool(jira_url and jira_proj and jira_email and jira_token)
    return {
        "github": {
            "configured": gh_token and bool(gh_repos),
            "status": "ready" if (gh_token and gh_repos) else "BLOCKED_UNCONFIGURED",
            "allowed_repos": gh_repos,
            "base_branch": os.getenv("GITHUB_BASE_BRANCH", "main").strip() or "main",
            "reason": None if (gh_token and gh_repos) else "GITHUB_TOKEN or GITHUB_SANDBOX_REPO/GITHUB_REPO not configured",
        },
        "jira": {
            "configured": jira_ok,
            "status": "ready" if jira_ok else "BLOCKED_UNCONFIGURED",
            "base_url": jira_url if jira_url else None,
            "project": jira_proj if jira_proj else None,
            "reason": None if jira_ok else "JIRA_BASE_URL, JIRA_PROJECT, JIRA_EMAIL, and JIRA_API_TOKEN required",
        },
    }


class GitHubProvider:
    """Real GitHub Issues + Remediation PR REST client with mandatory GET verification."""

    def __init__(
        self,
        *,
        token: Optional[str] = None,
        allowed_repos: Optional[set[str]] = None,
        base_branch: Optional[str] = None,
        api_base: str = "https://api.github.com",
        transport: Optional[httpx.AsyncBaseTransport] = None,
        timeout: float = 15.0,
    ) -> None:
        self._token = (token if token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
        self._allowed_repos = allowed_repos if allowed_repos is not None else get_allowed_github_repos()
        self._base_branch = (base_branch or os.getenv("GITHUB_BASE_BRANCH", "main") or "main").strip()
        self._api_base = api_base.rstrip("/")
        self._transport = transport
        self._timeout = timeout

    def _require_configured(self, repo: str) -> str:
        norm_repo = repo.strip()
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", norm_repo):
            raise ProviderError("POLICY_REJECTED", f"Invalid GitHub repository identifier '{repo}'")
        if self._allowed_repos and norm_repo not in self._allowed_repos:
            raise ProviderError(
                "POLICY_REJECTED",
                f"Repository '{norm_repo}' is outside allowed GitHub repositories {sorted(self._allowed_repos)}",
            )
        if not self._allowed_repos:
            raise BlockedUnconfiguredError(
                "No GitHub repository allowlist configured (set GITHUB_SANDBOX_REPO or GITHUB_REPO)"
            )
        if not self._token:
            raise BlockedUnconfiguredError("GITHUB_TOKEN is not configured")
        return norm_repo

    def _client(self) -> httpx.AsyncClient:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "CauseCall-Governance",
        }
        return httpx.AsyncClient(
            base_url=self._api_base,
            headers=headers,
            timeout=self._timeout,
            transport=self._transport,
        )

    async def _request(self, method: str, path: str, *, json_body: Any = None, uncertain_on_error: bool = False) -> httpx.Response:
        try:
            async with self._client() as client:
                resp = await client.request(method, path, json=json_body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if uncertain_on_error:
                raise ProviderUncertainError(f"GitHub {method} {path} outcome uncertain: {type(exc).__name__}") from exc
            raise ProviderError("PROVIDER_UNAVAILABLE", f"GitHub {method} {path} failed: {type(exc).__name__}", retryable=True) from exc

        if resp.status_code >= 500 or resp.status_code == 429:
            if uncertain_on_error:
                raise ProviderUncertainError(f"GitHub {method} {path} returned HTTP {resp.status_code}")
            raise ProviderError("PROVIDER_ERROR", f"GitHub {method} {path} returned HTTP {resp.status_code}", retryable=True)
        return resp

    async def find_issue_by_marker(self, repo: str, request_marker: str) -> Optional[ProviderResult]:
        """Search GitHub issues by unique request_marker and verify via GET readback."""
        norm_repo = self._require_configured(repo)
        marker_tag = f"CauseCall-Marker: {request_marker}"
        q = quote(f'repo:{norm_repo} is:issue "{request_marker}" in:body')
        search_resp = await self._request("GET", f"/search/issues?q={q}", uncertain_on_error=True)
        number: Optional[int] = None
        if search_resp.status_code == 200:
            items = search_resp.json().get("items") or []
            for item in items:
                if marker_tag in str(item.get("body") or ""):
                    number = int(item["number"])
                    break
        elif search_resp.status_code not in {404, 422}:
            raise ProviderUncertainError(f"GitHub marker search failed with HTTP {search_resp.status_code}")

        if number is None:
            list_resp = await self._request("GET", f"/repos/{norm_repo}/issues?state=all&per_page=30", uncertain_on_error=True)
            if list_resp.status_code == 200:
                for item in list_resp.json() or []:
                    if not item.get("pull_request") and marker_tag in str(item.get("body") or ""):
                        number = int(item["number"])
                        break
            else:
                raise ProviderUncertainError(f"GitHub issues listing failed with HTTP {list_resp.status_code}")

        if number is None:
            return None

        get_resp = await self._request("GET", f"/repos/{norm_repo}/issues/{number}", uncertain_on_error=True)
        if get_resp.status_code != 200:
            raise ProviderUncertainError(f"GitHub GET issue #{number} readback failed ({get_resp.status_code})")
        data = get_resp.json()
        if marker_tag not in str(data.get("body") or ""):
            raise ProviderUncertainError(f"GitHub issue #{number} missing marker on GET readback")
        return ProviderResult(
            provider="github_issue",
            external_id=f"GH-{data['number']}",
            external_url=str(data.get("html_url") or ""),
            verified_via_get=True,
            raw=data,
        )

    async def create_issue(
        self,
        *,
        repo: str,
        title: str,
        body: str,
        labels: Optional[list[str]] = None,
        request_marker: str,
    ) -> ProviderResult:
        norm_repo = self._require_configured(repo)
        guard = get_pii_guard()
        clean_title = guard.scrub(title, max_chars=200).scrubbed_text
        clean_body = guard.scrub(body, max_chars=3500).scrubbed_text
        marker_line = f"\n\nCauseCall-Marker: {request_marker}"
        full_body = f"{clean_body}{marker_line}"
        clean_labels = [re.sub(r"[^a-zA-Z0-9_-]", "-", str(lb))[:32] for lb in (labels or ["causecall"])][:5]

        post_resp = await self._request(
            "POST",
            f"/repos/{norm_repo}/issues",
            json_body={"title": clean_title, "body": full_body, "labels": clean_labels},
            uncertain_on_error=True,
        )
        if post_resp.status_code not in {200, 201}:
            raise ProviderError("PROVIDER_ERROR", f"GitHub create issue failed ({post_resp.status_code}): {post_resp.text[:200]}")
        created = post_resp.json()
        number = created.get("number")
        if not number:
            raise ProviderUncertainError("GitHub create issue response missing issue number")

        get_resp = await self._request("GET", f"/repos/{norm_repo}/issues/{number}", uncertain_on_error=True)
        if get_resp.status_code != 200:
            raise ProviderUncertainError(f"Mandatory GET readback failed for GitHub issue #{number} ({get_resp.status_code})")
        verified = get_resp.json()
        if f"CauseCall-Marker: {request_marker}" not in str(verified.get("body") or ""):
            raise ProviderUncertainError(f"GitHub issue #{number} failed marker verification on GET readback")

        return ProviderResult(
            provider="github_issue",
            external_id=f"GH-{verified['number']}",
            external_url=str(verified.get("html_url") or created.get("html_url") or ""),
            verified_via_get=True,
            raw=verified,
        )

    async def find_pr_by_marker(self, repo: str, request_marker: str) -> Optional[ProviderResult]:
        """Search GitHub pull requests by unique request_marker and verify via GET readback."""
        norm_repo = self._require_configured(repo)
        marker_tag = f"CauseCall-Marker: {request_marker}"
        q = quote(f'repo:{norm_repo} is:pr "{request_marker}" in:body')
        search_resp = await self._request("GET", f"/search/issues?q={q}", uncertain_on_error=True)
        number: Optional[int] = None
        if search_resp.status_code == 200:
            for item in search_resp.json().get("items") or []:
                if marker_tag in str(item.get("body") or ""):
                    number = int(item["number"])
                    break
        elif search_resp.status_code not in {404, 422}:
            raise ProviderUncertainError(f"GitHub PR marker search failed ({search_resp.status_code})")

        if number is None:
            list_resp = await self._request("GET", f"/repos/{norm_repo}/pulls?state=all&per_page=30", uncertain_on_error=True)
            if list_resp.status_code == 200:
                for pr in list_resp.json() or []:
                    if marker_tag in str(pr.get("body") or ""):
                        number = int(pr["number"])
                        break
            else:
                raise ProviderUncertainError(f"GitHub PR listing failed ({list_resp.status_code})")

        if number is None:
            return None

        get_resp = await self._request("GET", f"/repos/{norm_repo}/pulls/{number}", uncertain_on_error=True)
        if get_resp.status_code != 200:
            raise ProviderUncertainError(f"GitHub GET PR #{number} readback failed ({get_resp.status_code})")
        data = get_resp.json()
        if marker_tag not in str(data.get("body") or ""):
            raise ProviderUncertainError(f"GitHub PR #{number} missing marker on GET readback")
        return ProviderResult(
            provider="github_pr",
            external_id=f"PR-{data['number']}",
            external_url=str(data.get("html_url") or ""),
            verified_via_get=True,
            raw=data,
        )

    async def create_remediation_pr(
        self,
        *,
        repo: str,
        branch_name: str,
        title: str,
        body: str,
        file_changes: dict[str, str],
        commit_message: str,
        request_marker: str,
        base_branch: Optional[str] = None,
    ) -> ProviderResult:
        norm_repo = self._require_configured(repo)
        target_base = (base_branch or self._base_branch).strip()
        clean_branch = branch_name.strip().lstrip("/")
        if not clean_branch or clean_branch in {target_base, "main", "master"}:
            raise ProviderError("POLICY_REJECTED", f"Invalid remediation branch '{branch_name}'")
        if not re.fullmatch(r"causecall/[A-Za-z0-9_./-]+", clean_branch) or ".." in clean_branch:
            raise ProviderError("POLICY_REJECTED", f"Remediation branch '{clean_branch}' must match causecall/*")

        if not file_changes:
            raise ProviderError("POLICY_REJECTED", "Remediation PR requires at least one allowlisted file change")
        for fpath in file_changes:
            norm_path = fpath.strip().replace("\\", "/")
            if norm_path.startswith("/") or ".." in norm_path or norm_path not in _ALLOWLISTED_REMEDIATION_PATHS:
                raise ProviderError("POLICY_REJECTED", f"File '{fpath}' is not in allowlisted remediation paths")

        # 1. Resolve base branch head SHA
        ref_resp = await self._request("GET", f"/repos/{norm_repo}/git/ref/heads/{target_base}", uncertain_on_error=True)
        if ref_resp.status_code != 200:
            raise ProviderError("PROVIDER_ERROR", f"Failed to read base branch '{target_base}' ({ref_resp.status_code})")
        base_sha = str((ref_resp.json().get("object") or {}).get("sha") or "")
        if not base_sha:
            raise ProviderError("PROVIDER_ERROR", f"Base branch '{target_base}' returned empty SHA")

        # 2. Create branch (or reuse if already created on prior retry)
        create_ref_resp = await self._request(
            "POST",
            f"/repos/{norm_repo}/git/refs",
            json_body={"ref": f"refs/heads/{clean_branch}", "sha": base_sha},
            uncertain_on_error=True,
        )
        if create_ref_resp.status_code not in {200, 201}:
            if create_ref_resp.status_code == 422:
                check_ref = await self._request("GET", f"/repos/{norm_repo}/git/ref/heads/{clean_branch}", uncertain_on_error=True)
                if check_ref.status_code != 200:
                    raise ProviderError("PROVIDER_ERROR", f"Branch creation failed and branch not found ({create_ref_resp.status_code})")
            else:
                raise ProviderError("PROVIDER_ERROR", f"Failed to create branch '{clean_branch}' ({create_ref_resp.status_code})")

        # 3. Commit allowlisted file changes on branch
        for raw_path, new_content in file_changes.items():
            norm_path = raw_path.strip().replace("\\", "/")
            file_get = await self._request(
                "GET",
                f"/repos/{norm_repo}/contents/{norm_path}?ref={quote(clean_branch)}",
                uncertain_on_error=True,
            )
            existing_sha: Optional[str] = None
            if file_get.status_code == 200:
                existing_data = file_get.json()
                existing_sha = existing_data.get("sha")
                existing_b64 = str(existing_data.get("content") or "").replace("\n", "")
                if existing_b64:
                    try:
                        decoded = base64.b64decode(existing_b64).decode("utf-8", errors="replace")
                        if decoded == new_content:
                            continue
                    except Exception:
                        pass
            elif file_get.status_code != 404:
                raise ProviderError("PROVIDER_ERROR", f"Failed reading '{norm_path}' on branch ({file_get.status_code})")

            put_payload: dict[str, Any] = {
                "message": commit_message[:200],
                "content": base64.b64encode(new_content.encode("utf-8")).decode("ascii"),
                "branch": clean_branch,
            }
            if existing_sha:
                put_payload["sha"] = existing_sha

            put_resp = await self._request(
                "PUT",
                f"/repos/{norm_repo}/contents/{norm_path}",
                json_body=put_payload,
                uncertain_on_error=True,
            )
            if put_resp.status_code not in {200, 201}:
                raise ProviderError("PROVIDER_ERROR", f"Failed committing '{norm_path}' ({put_resp.status_code})")

        # 4. Open PR (never auto-merge)
        guard = get_pii_guard()
        clean_title = guard.scrub(title, max_chars=200).scrubbed_text
        clean_body = guard.scrub(body, max_chars=3500).scrubbed_text
        full_body = f"{clean_body}\n\nCauseCall-Marker: {request_marker}"

        pr_resp = await self._request(
            "POST",
            f"/repos/{norm_repo}/pulls",
            json_body={
                "title": clean_title,
                "body": full_body,
                "head": clean_branch,
                "base": target_base,
            },
            uncertain_on_error=True,
        )
        if pr_resp.status_code not in {200, 201}:
            raise ProviderError("PROVIDER_ERROR", f"GitHub create PR failed ({pr_resp.status_code}): {pr_resp.text[:200]}")

        pr_data = pr_resp.json()
        pr_number = pr_data.get("number")
        if not pr_number:
            raise ProviderUncertainError("GitHub PR creation response missing PR number")

        # 5. Mandatory GET readback
        get_pr = await self._request("GET", f"/repos/{norm_repo}/pulls/{pr_number}", uncertain_on_error=True)
        if get_pr.status_code != 200:
            raise ProviderUncertainError(f"Mandatory GET readback failed for GitHub PR #{pr_number} ({get_pr.status_code})")
        verified_pr = get_pr.json()
        if f"CauseCall-Marker: {request_marker}" not in str(verified_pr.get("body") or ""):
            raise ProviderUncertainError(f"GitHub PR #{pr_number} missing marker on GET readback")
        if (verified_pr.get("base") or {}).get("ref") != target_base:
            raise ProviderUncertainError(f"GitHub PR #{pr_number} base branch mismatch on GET readback")

        return ProviderResult(
            provider="github_pr",
            external_id=f"PR-{verified_pr['number']}",
            external_url=str(verified_pr.get("html_url") or pr_data.get("html_url") or ""),
            verified_via_get=True,
            raw=verified_pr,
        )


class JiraProvider:
    """Real Jira Cloud REST v3 client with assignee/priority/labels and GET readback."""

    _SEVERITY_TO_PRIORITY = {
        "P1": "Highest",
        "P2": "High",
        "P3": "Medium",
        "P4": "Low",
    }

    def __init__(
        self,
        *,
        base_url: Optional[str] = None,
        project: Optional[str] = None,
        email: Optional[str] = None,
        api_token: Optional[str] = None,
        allowed_projects: Optional[set[str]] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
        timeout: float = 15.0,
    ) -> None:
        self._base_url = (base_url if base_url is not None else os.getenv("JIRA_BASE_URL", "")).strip().rstrip("/")
        self._project = (project if project is not None else os.getenv("JIRA_PROJECT", "")).strip().upper()
        self._email = (email if email is not None else os.getenv("JIRA_EMAIL", "")).strip()
        self._api_token = (api_token if api_token is not None else os.getenv("JIRA_API_TOKEN", "")).strip()
        self._allowed_projects = allowed_projects if allowed_projects is not None else get_allowed_jira_projects()
        if self._project and self._project not in self._allowed_projects:
            self._allowed_projects = set(self._allowed_projects) | {self._project}
        self._transport = transport
        self._timeout = timeout

    def _require_configured(self, project: str) -> tuple[str, str]:
        if not (self._base_url and self._project and self._email and self._api_token):
            raise BlockedUnconfiguredError(
                "JIRA_BASE_URL, JIRA_PROJECT, JIRA_EMAIL, and JIRA_API_TOKEN are required"
            )
        safe_base = _validate_safe_https_url(self._base_url)
        norm_project = (project or self._project).strip().upper()
        if not re.fullmatch(r"[A-Z0-9_]{1,32}", norm_project):
            raise ProviderError("POLICY_REJECTED", f"Invalid Jira project key '{project}'")
        if self._allowed_projects and norm_project not in self._allowed_projects:
            raise ProviderError(
                "POLICY_REJECTED",
                f"Jira project '{norm_project}' is not in allowed projects {sorted(self._allowed_projects)}",
            )
        return safe_base, norm_project

    def _client(self, base_url: str) -> httpx.AsyncClient:
        creds = base64.b64encode(f"{self._email}:{self._api_token}".encode("utf-8")).decode("ascii")
        headers = {
            "Authorization": f"Basic {creds}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }
        return httpx.AsyncClient(
            base_url=base_url,
            headers=headers,
            timeout=self._timeout,
            transport=self._transport,
        )

    async def _request(self, base_url: str, method: str, path: str, *, json_body: Any = None, uncertain_on_error: bool = False) -> httpx.Response:
        try:
            async with self._client(base_url) as client:
                resp = await client.request(method, path, json=json_body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if uncertain_on_error:
                raise ProviderUncertainError(f"Jira {method} {path} outcome uncertain: {type(exc).__name__}") from exc
            raise ProviderError("PROVIDER_UNAVAILABLE", f"Jira {method} {path} failed: {type(exc).__name__}", retryable=True) from exc

        if resp.status_code >= 500 or resp.status_code == 429:
            if uncertain_on_error:
                raise ProviderUncertainError(f"Jira {method} {path} returned HTTP {resp.status_code}")
            raise ProviderError("PROVIDER_ERROR", f"Jira {method} {path} returned HTTP {resp.status_code}", retryable=True)
        return resp

    @staticmethod
    def _adf_to_text(desc: Any) -> str:
        if desc is None:
            return ""
        if isinstance(desc, str):
            return desc
        parts: list[str] = []
        if isinstance(desc, dict):
            if "text" in desc:
                parts.append(str(desc["text"]))
            for child in desc.get("content") or []:
                parts.append(JiraProvider._adf_to_text(child))
        elif isinstance(desc, list):
            for item in desc:
                parts.append(JiraProvider._adf_to_text(item))
        return "\n".join(p for p in parts if p)

    @classmethod
    def _verify_marker_on_issue_get(cls, issue_data: dict[str, Any], request_marker: str) -> None:
        fields = issue_data.get("fields") or {}
        desc_text = cls._adf_to_text(fields.get("description"))
        if desc_text and f"CauseCall-Marker: {request_marker}" not in desc_text and request_marker not in desc_text:
            raise ProviderUncertainError(
                f"Jira GET readback for {issue_data.get('key')} failed full request_marker verification"
            )

    @staticmethod
    def _adf_description(text: str, marker: str) -> dict[str, Any]:
        return {
            "type": "doc",
            "version": 1,
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": text}],
                },
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": f"CauseCall-Marker: {marker}"}],
                },
            ],
        }

    async def _resolve_assignee_account_id(self, base_url: str, assignee: Optional[str]) -> Optional[str]:
        if not assignee or not assignee.strip():
            return None
        query = assignee.strip()
        resp = await self._request(
            base_url, "GET", f"/rest/api/3/user/search?query={quote(query)}"
        )
        if resp.status_code == 200:
            users = resp.json()
            if isinstance(users, list) and users:
                account_id = users[0].get("accountId")
                if account_id:
                    return str(account_id)
        return None

    async def find_issue_by_marker(self, project: str, request_marker: str) -> Optional[ProviderResult]:
        """Search Jira by JQL marker label/text and verify via GET readback."""
        base_url, norm_project = self._require_configured(project)
        marker_label = _sanitize_marker_label(request_marker)
        jql = f'project = "{norm_project}" AND (labels = "{marker_label}" OR text ~ "{request_marker}")'
        encoded = quote(jql)

        resp = await self._request(base_url, "GET", f"/rest/api/3/search/jql?jql={encoded}&fields=summary,labels,priority,status", uncertain_on_error=True)
        if resp.status_code in {404, 410}:
            resp = await self._request(base_url, "GET", f"/rest/api/3/search?jql={encoded}&fields=summary,labels,priority,status", uncertain_on_error=True)
        if resp.status_code != 200:
            raise ProviderUncertainError(f"Jira JQL marker search failed ({resp.status_code})")

        issues = resp.json().get("issues") or []
        if not issues:
            return None
        issue_key = str(issues[0].get("key") or "")
        if not issue_key:
            return None

        get_resp = await self._request(
            base_url,
            "GET",
            f"/rest/api/3/issue/{quote(issue_key)}?fields=summary,status,priority,labels,assignee,description",
            uncertain_on_error=True,
        )
        if get_resp.status_code != 200:
            raise ProviderUncertainError(f"Jira GET {issue_key} readback failed ({get_resp.status_code})")
        data = get_resp.json()
        self._verify_marker_on_issue_get(data, request_marker)
        return ProviderResult(
            provider="jira_ticket",
            external_id=str(data.get("key") or issue_key),
            external_url=f"{base_url}/browse/{data.get('key') or issue_key}",
            verified_via_get=True,
            raw=data,
        )

    async def create_issue(
        self,
        *,
        project: str,
        summary: str,
        description: str,
        priority: str = "P2",
        labels: Optional[list[str]] = None,
        assignee: Optional[str] = None,
        request_marker: str,
    ) -> ProviderResult:
        base_url, norm_project = self._require_configured(project)
        guard = get_pii_guard()
        clean_summary = guard.scrub(summary, max_chars=240).scrubbed_text
        clean_desc = guard.scrub(description, max_chars=3000).scrubbed_text
        jira_priority = self._SEVERITY_TO_PRIORITY.get(priority.upper(), priority)
        marker_label = _sanitize_marker_label(request_marker)
        safe_labels = [
            re.sub(r"[^a-zA-Z0-9_-]", "-", str(lb))[:40]
            for lb in (labels or ["causecall"])
            if str(lb).strip()
        ]
        if marker_label not in safe_labels:
            safe_labels.append(marker_label)

        fields: dict[str, Any] = {
            "project": {"key": norm_project},
            "issuetype": {"name": "Bug"},
            "summary": clean_summary,
            "description": self._adf_description(clean_desc, request_marker),
            "priority": {"name": jira_priority},
            "labels": safe_labels[:10],
        }

        account_id = await self._resolve_assignee_account_id(base_url, assignee)
        if account_id:
            fields["assignee"] = {"accountId": account_id}

        post_resp = await self._request(
            base_url,
            "POST",
            "/rest/api/3/issue",
            json_body={"fields": fields},
            uncertain_on_error=True,
        )
        if post_resp.status_code not in {200, 201}:
            raise ProviderError("PROVIDER_ERROR", f"Jira create issue failed ({post_resp.status_code}): {post_resp.text[:250]}")

        created = post_resp.json()
        issue_key = str(created.get("key") or "")
        if not issue_key:
            raise ProviderUncertainError("Jira create issue response missing issue key")

        # Mandatory GET readback
        get_resp = await self._request(
            base_url,
            "GET",
            f"/rest/api/3/issue/{quote(issue_key)}?fields=summary,status,priority,labels,assignee,description",
            uncertain_on_error=True,
        )
        if get_resp.status_code != 200:
            raise ProviderUncertainError(f"Mandatory Jira GET readback failed for {issue_key} ({get_resp.status_code})")
        verified = get_resp.json()
        if str(verified.get("key") or "") != issue_key:
            raise ProviderUncertainError(f"Jira GET readback key mismatch for {issue_key}")
        self._verify_marker_on_issue_get(verified, request_marker)

        return ProviderResult(
            provider="jira_ticket",
            external_id=issue_key,
            external_url=f"{base_url}/browse/{issue_key}",
            verified_via_get=True,
            raw=verified,
        )
