#!/usr/bin/env python3
"""CauseCall environment, tooling, and provider preflight check (never logs secrets)."""

from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]

REQUIRED_PYTHON_MODULES = (
    "fastapi",
    "pydantic",
    "httpx",
    "google.genai",
    "langgraph",
    "mcp",
    "pytest",
    "yaml",
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _load_env_file(env_path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not env_path.is_file():
        return values
    for raw_line in env_path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key:
            values[key] = val
    return values


def _run_cmd(cmd: list[str], *, timeout: int = 8) -> tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except FileNotFoundError:
        return 127, "", "command not found"
    except subprocess.TimeoutExpired:
        return 124, "", f"timed out after {timeout}s"


def _adc_candidate_paths(env: dict[str, str]) -> list[Path]:
    candidates: list[Path] = []
    explicit = env.get("GOOGLE_APPLICATION_CREDENTIALS", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    if os.name == "nt":
        appdata = os.environ.get("APPDATA", "")
        if appdata:
            candidates.append(Path(appdata) / "gcloud" / "application_default_credentials.json")
    home = Path.home()
    candidates.append(home / ".config" / "gcloud" / "application_default_credentials.json")
    return candidates


def _check_python() -> dict[str, Any]:
    ver_ok = sys.version_info >= (3, 11)
    modules: dict[str, bool] = {}
    for mod in REQUIRED_PYTHON_MODULES:
        try:
            importlib.import_module(mod)
            modules[mod] = True
        except Exception:
            modules[mod] = False
    missing = [name for name, ok in modules.items() if not ok]
    status = "PASS" if (ver_ok and not missing) else "BLOCKED"
    return {
        "status": status,
        "version": sys.version.split()[0],
        "executable": sys.executable,
        "modules": modules,
        "missing_modules": missing,
    }


def _check_playwright() -> dict[str, Any]:
    installed = False
    try:
        importlib.import_module("playwright")
        installed = True
    except Exception:
        installed = False

    browser_dirs: list[str] = []
    localappdata = os.environ.get("LOCALAPPDATA")
    if localappdata:
        p = Path(localappdata) / "ms-playwright"
        if p.exists():
            browser_dirs.append(str(p))
    cache_dir = Path.home() / ".cache" / "ms-playwright"
    if cache_dir.exists():
        browser_dirs.append(str(cache_dir))

    status = "PASS" if (installed and browser_dirs) else "BLOCKED"
    notes = (
        "Playwright Python package and browser cache present"
        if status == "PASS"
        else "Install playwright in active Python and run playwright install chromium"
    )
    return {
        "status": status,
        "package_installed": installed,
        "browser_cache_found": bool(browser_dirs),
        "notes": notes,
    }


def _check_node() -> dict[str, Any]:
    node_bin = shutil.which("node")
    npm_bin = shutil.which("npm")
    if not node_bin or not npm_bin:
        return {"status": "BLOCKED", "node": bool(node_bin), "npm": bool(npm_bin)}
    rc_n, out_n, _ = _run_cmd([node_bin, "--version"])
    rc_m, out_m, _ = _run_cmd([npm_bin, "--version"])
    ok = rc_n == 0 and rc_m == 0
    return {
        "status": "PASS" if ok else "BLOCKED",
        "node_version": out_n,
        "npm_version": out_m,
    }


def _check_git() -> dict[str, Any]:
    git_bin = shutil.which("git")
    if not git_bin:
        return {"status": "BLOCKED", "notes": "git not found"}
    rc_v, out_v, _ = _run_cmd([git_bin, "--version"])
    rc_b, out_b, _ = _run_cmd([git_bin, "rev-parse", "--abbrev-ref", "HEAD"])
    rc_s, out_s, _ = _run_cmd([git_bin, "rev-parse", "HEAD"])
    ok = rc_v == 0 and rc_s == 0
    return {
        "status": "PASS" if ok else "BLOCKED",
        "version": out_v,
        "branch": out_b if rc_b == 0 else None,
        "head_sha": out_s if rc_s == 0 else None,
    }


def _check_docker(offline: bool) -> dict[str, Any]:
    docker_bin = shutil.which("docker")
    if not docker_bin:
        return {"status": "BLOCKED", "cli_installed": False, "daemon_running": False}
    rc_v, out_v, _ = _run_cmd([docker_bin, "--version"])
    if offline:
        rc_i, _, err_i = _run_cmd([docker_bin, "info", "--format", "{{.ServerVersion}}"], timeout=4)
        return {
            "status": "PASS" if (rc_v == 0 and rc_i == 0) else "BLOCKED",
            "cli_installed": rc_v == 0,
            "cli_version": out_v,
            "daemon_running": rc_i == 0,
            "notes": "Docker daemon running" if rc_i == 0 else f"Docker daemon stopped/unreachable ({err_i or 'no response'})",
        }
    rc_i, out_i, err_i = _run_cmd([docker_bin, "info", "--format", "{{.ServerVersion}}"], timeout=6)
    return {
        "status": "PASS" if (rc_v == 0 and rc_i == 0) else "BLOCKED",
        "cli_installed": rc_v == 0,
        "cli_version": out_v,
        "daemon_running": rc_i == 0,
        "server_version": out_i if rc_i == 0 else None,
        "notes": None if rc_i == 0 else err_i,
    }


def _check_gcloud(offline: bool) -> dict[str, Any]:
    gcloud_bin = shutil.which("gcloud")
    if not gcloud_bin and os.name == "nt":
        localappdata = os.environ.get("LOCALAPPDATA")
        if localappdata:
            standard_cmd = Path(localappdata) / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin" / "gcloud.cmd"
            if standard_cmd.is_file():
                gcloud_bin = str(standard_cmd)
                sdk_bin_dir = str(standard_cmd.parent)
                if sdk_bin_dir not in os.environ.get("PATH", ""):
                    os.environ["PATH"] = f"{sdk_bin_dir}{os.pathsep}{os.environ.get('PATH', '')}"
    if not gcloud_bin:
        return {"status": "BLOCKED", "installed": False, "notes": "gcloud CLI not found in PATH"}
    rc_v, out_v, _ = _run_cmd([gcloud_bin, "--version"])
    first_line = out_v.splitlines()[0] if out_v else ""
    rc_p, out_p, _ = _run_cmd([gcloud_bin, "config", "get-value", "project"])
    rc_a, out_a, _ = _run_cmd([gcloud_bin, "auth", "list", "--filter=status:ACTIVE", "--format=value(account)"])
    project = out_p if rc_p == 0 and out_p != "(unset)" else None
    account = out_a.splitlines()[0] if rc_a == 0 and out_a else None
    ok = rc_v == 0 and bool(account)
    return {
        "status": "PASS" if ok else "BLOCKED",
        "installed": True,
        "version": first_line,
        "active_account": account,
        "configured_project": project,
        "offline": offline,
    }


def _check_gh(offline: bool) -> dict[str, Any]:
    gh_bin = shutil.which("gh")
    if not gh_bin:
        return {"status": "BLOCKED", "installed": False, "notes": "gh CLI not found in PATH"}
    rc_v, out_v, _ = _run_cmd([gh_bin, "--version"])
    if offline:
        hosts_candidates = []
        appdata = os.environ.get("APPDATA")
        if appdata:
            hosts_candidates.append(Path(appdata) / "GitHub CLI" / "hosts.yml")
        hosts_candidates.append(Path.home() / ".config" / "gh" / "hosts.yml")
        hosts_found = any(p.is_file() and p.stat().st_size > 0 for p in hosts_candidates)
        return {
            "status": "PASS" if (rc_v == 0 and hosts_found) else "BLOCKED",
            "installed": True,
            "version": out_v.splitlines()[0] if out_v else "",
            "local_hosts_configured": hosts_found,
            "notes": "Offline check verified local gh hosts config" if hosts_found else "No local gh auth hosts.yml found",
        }
    rc_s, out_s, err_s = _run_cmd([gh_bin, "auth", "status"], timeout=8)
    combined = (out_s + "\n" + err_s).strip()
    logged_in_line = next((line.strip() for line in combined.splitlines() if "Logged in" in line), None)
    return {
        "status": "PASS" if rc_s == 0 else "BLOCKED",
        "installed": True,
        "version": out_v.splitlines()[0] if out_v else "",
        "authenticated": rc_s == 0,
        "account_summary": logged_in_line,
    }


def _check_adc(env: dict[str, str]) -> dict[str, Any]:
    for candidate in _adc_candidate_paths(env):
        if candidate.is_file():
            try:
                data = json.loads(candidate.read_text(encoding="utf-8"))
                cred_type = str(data.get("type") or "unknown")
                has_quota_project = bool(data.get("quota_project_id"))
                return {
                    "status": "PASS",
                    "present": True,
                    "credential_type": cred_type,
                    "has_quota_project": has_quota_project,
                }
            except Exception as exc:
                return {"status": "BLOCKED", "present": True, "notes": f"Invalid ADC JSON: {type(exc).__name__}"}
    return {"status": "BLOCKED", "present": False, "notes": "ADC credentials file not found"}


def _check_gemini_vertex_live(env: dict[str, str], adc_ok: bool, offline: bool) -> dict[str, Any]:
    api_key_present = bool(env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY"))
    use_vertex = env.get("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true", "yes"}
    project = env.get("GOOGLE_CLOUD_PROJECT", "").strip()
    location = env.get("GOOGLE_CLOUD_LOCATION", "global").strip() or "global"
    live_location = env.get("GEMINI_LIVE_LOCATION", "asia-south1").strip() or "asia-south1"
    text_model = env.get("GEMINI_TEXT_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen"
    pro_model = env.get("GEMINI_PRO_MODEL", "gemini-4-argon").strip() or "gemini-4-argon"
    live_model = env.get("GEMINI_LIVE_MODEL", "gemini-3.8-live").strip() or "gemini-3.8-live"
    evidence_bucket = env.get("CAUSECALL_EVIDENCE_BUCKET", "causecall-evidence-artifacts").strip() or "causecall-evidence-artifacts"

    vertex_configured = use_vertex and bool(project) and adc_ok
    configured = api_key_present or vertex_configured

    info: dict[str, Any] = {
        "api_key_present": api_key_present,
        "use_vertexai": use_vertex,
        "project_configured": bool(project),
        "location": location,
        "live_location": live_location,
        "text_model": text_model,
        "pro_model": pro_model,
        "live_model": live_model,
        "evidence_bucket": evidence_bucket,
    }
    if not configured:
        missing = []
        if not api_key_present:
            missing.append("GEMINI_API_KEY (or Vertex AI config)")
        if use_vertex and not project:
            missing.append("GOOGLE_CLOUD_PROJECT")
        if use_vertex and not adc_ok:
            missing.append("ADC")
        return {
            **info,
            "status": "BLOCKED",
            "notes": f"Missing configuration: {', '.join(missing)}",
        }

    if offline:
        return {
            **info,
            "status": "SKIPPED",
            "notes": "Offline mode: configuration present, live API probe skipped",
        }

    try:
        from google import genai  # type: ignore[import]

        if vertex_configured:
            client = genai.Client(vertexai=True, project=project, location=location)
        else:
            client = genai.Client(api_key=env.get("GEMINI_API_KEY") or env.get("GOOGLE_API_KEY"))
        resp = client.models.generate_content(
            model=text_model,
            contents="Reply with OK",
            config={"max_output_tokens": 8},
        )
        ok = bool(getattr(resp, "text", None) is not None)
        return {
            **info,
            "status": "PASS" if ok else "BLOCKED",
            "probe": "generate_content",
            "notes": "Live text generation probe succeeded" if ok else "Empty response from Gemini API",
        }
    except Exception as exc:
        return {
            **info,
            "status": "BLOCKED",
            "probe": "generate_content",
            "notes": f"Probe failed: {type(exc).__name__}",
        }


def _check_firestore(env: dict[str, str], adc_ok: bool, offline: bool) -> dict[str, Any]:
    state_backend = env.get("STATE_BACKEND", "sqlite").strip().lower()
    project = (env.get("FIRESTORE_PROJECT") or env.get("GOOGLE_CLOUD_PROJECT") or "").strip()
    info = {
        "state_backend": state_backend,
        "project_configured": bool(project),
        "adc_present": adc_ok,
    }
    if not project or not adc_ok:
        return {
            **info,
            "status": "BLOCKED",
            "notes": "FIRESTORE_PROJECT / GOOGLE_CLOUD_PROJECT and ADC required for Firestore",
        }
    if offline:
        return {
            **info,
            "status": "SKIPPED",
            "notes": "Offline mode: Firestore connectivity probe skipped",
        }
    try:
        from google.cloud import firestore  # type: ignore[import]

        client = firestore.Client(project=project)
        _ = list(client.collections())
        return {
            **info,
            "status": "PASS",
            "notes": "Firestore client reachable",
        }
    except Exception as exc:
        return {
            **info,
            "status": "BLOCKED",
            "notes": f"Firestore probe failed: {type(exc).__name__}",
        }


def _check_jira(env: dict[str, str], offline: bool) -> dict[str, Any]:
    required_vars = ("JIRA_BASE_URL", "JIRA_PROJECT", "JIRA_EMAIL", "JIRA_API_TOKEN")
    presence = {name: bool(env.get(name, "").strip()) for name in required_vars}
    missing = [name for name, ok in presence.items() if not ok]
    if missing:
        return {
            "status": "BLOCKED",
            "configured": presence,
            "missing_vars": missing,
            "notes": "Jira sandbox credentials not configured",
        }
    if offline:
        return {
            "status": "SKIPPED",
            "configured": presence,
            "notes": "Offline mode: Jira API probe skipped",
        }
    try:
        import httpx

        base = env["JIRA_BASE_URL"].rstrip("/")
        with httpx.Client(timeout=8.0) as client:
            resp = client.get(
                f"{base}/rest/api/3/myself",
                auth=(env["JIRA_EMAIL"], env["JIRA_API_TOKEN"]),
                headers={"Accept": "application/json"},
            )
        return {
            "status": "PASS" if resp.status_code == 200 else "BLOCKED",
            "configured": presence,
            "http_status": resp.status_code,
        }
    except Exception as exc:
        return {
            "status": "BLOCKED",
            "configured": presence,
            "notes": f"Jira probe failed: {type(exc).__name__}",
        }


def _check_github_token(env: dict[str, str], offline: bool) -> dict[str, Any]:
    token_present = bool(env.get("GITHUB_TOKEN", "").strip())
    repo_configured = bool(env.get("GITHUB_REPO", "").strip())
    sandbox_repo_configured = bool(env.get("GITHUB_SANDBOX_REPO", "").strip())
    info = {
        "GITHUB_TOKEN_present": token_present,
        "GITHUB_REPO_configured": repo_configured,
        "GITHUB_SANDBOX_REPO_configured": sandbox_repo_configured,
    }
    if not token_present:
        return {
            **info,
            "status": "BLOCKED",
            "notes": "GITHUB_TOKEN not set in environment",
        }
    if offline:
        return {
            **info,
            "status": "SKIPPED",
            "notes": "Offline mode: GitHub API token probe skipped",
        }
    try:
        import httpx

        with httpx.Client(timeout=8.0) as client:
            resp = client.get(
                "https://api.github.com/user",
                headers={
                    "Authorization": f"Bearer {env['GITHUB_TOKEN'].strip()}",
                    "Accept": "application/vnd.github+json",
                },
            )
        return {
            **info,
            "status": "PASS" if resp.status_code == 200 else "BLOCKED",
            "http_status": resp.status_code,
        }
    except Exception as exc:
        return {
            **info,
            "status": "BLOCKED",
            "notes": f"GitHub probe failed: {type(exc).__name__}",
        }


def run_preflight(*, offline: bool = False, env_file: Path | None = None) -> dict[str, Any]:
    """Run all preflight checks and return a secret-free PASS/BLOCKED matrix."""
    merged_env = dict(os.environ)
    if env_file is not None:
        merged_env.update(_load_env_file(env_file))

    adc_res = _check_adc(merged_env)
    adc_ok = adc_res["status"] == "PASS"

    checks: dict[str, dict[str, Any]] = {
        "python": _check_python(),
        "playwright": _check_playwright(),
        "node": _check_node(),
        "git": _check_git(),
        "docker": _check_docker(offline),
        "gcloud": _check_gcloud(offline),
        "github_cli": _check_gh(offline),
        "adc": adc_res,
        "gemini_vertex_live": _check_gemini_vertex_live(merged_env, adc_ok, offline),
        "firestore": _check_firestore(merged_env, adc_ok, offline),
        "jira": _check_jira(merged_env, offline),
        "github_token": _check_github_token(merged_env, offline),
        "reviewer_access_code": {
            "status": "PASS" if bool(merged_env.get("CAUSECALL_REVIEWER_ACCESS_CODE", "").strip()) else "BLOCKED",
            "configured": bool(merged_env.get("CAUSECALL_REVIEWER_ACCESS_CODE", "").strip()),
        },
    }

    counts = {"pass": 0, "blocked": 0, "skipped": 0}
    for check in checks.values():
        st = str(check.get("status", "BLOCKED")).lower()
        if st == "pass":
            counts["pass"] += 1
        elif st == "skipped":
            counts["skipped"] += 1
        else:
            counts["blocked"] += 1

    overall = "PASS" if counts["blocked"] == 0 else "BLOCKED"
    return {
        "schema_version": 1,
        "timestamp_utc": _utc_now(),
        "offline": offline,
        "repo_root": str(REPO_ROOT),
        "summary": {**counts, "overall": overall},
        "checks": checks,
    }


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CauseCall local & cloud preflight check (secret-safe).")
    parser.add_argument("--offline", action="store_true", help="Skip outbound provider/API network probes.")
    parser.add_argument("--env-file", type=Path, default=None, help="Optional .env file to check (values are never logged).")
    parser.add_argument("--json-out", type=Path, default=None, help="Optional file path to write JSON matrix.")
    parser.add_argument("--strict", action="store_true", help="Exit 1 if any check is BLOCKED.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    matrix = run_preflight(offline=args.offline, env_file=args.env_file)
    rendered = json.dumps(matrix, indent=2)
    print(rendered)

    if args.json_out is not None:
        args.json_out.parent.mkdir(parents=True, exist_ok=True)
        args.json_out.write_text(rendered + "\n", encoding="utf-8")

    if args.strict and matrix["summary"]["blocked"] > 0:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
