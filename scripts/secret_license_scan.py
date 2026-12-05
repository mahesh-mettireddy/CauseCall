#!/usr/bin/env python3
"""Scan tracked repository files for accidental secrets, private mail links, and license files."""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]

SENSITIVE_PATH_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("staged_env_file", re.compile(r"(?:^|/)\.env(?:\..+)?$")),
    ("private_key_file", re.compile(r"\.(?:pem|key|p12|pfx)$", re.IGNORECASE)),
    ("credential_json_file", re.compile(r"(?:^|/)(?:application_default_credentials|.*service[-_]?account.*)\.json$", re.IGNORECASE)),
    ("sqlite_db_file", re.compile(r"\.(?:db|sqlite|sqlite3)$", re.IGNORECASE)),
)

ALLOWED_ENV_FILES = {".env.example", ".env.template"}

SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("google_api_key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("github_token", re.compile(r"(?:ghp|gho|ghu|ghs|ghr)_[0-9A-Za-z]{20,}|github_pat_[0-9A-Za-z_]{20,}")),
    ("groq_api_key", re.compile(r"gsk_[0-9A-Za-z]{20,}")),
    ("huggingface_token", re.compile(r"hf_[0-9A-Za-z]{20,}")),
    ("sk_secret_key", re.compile(r"sk-(?:proj-|live-|test-)?[0-9A-Za-z_-]{20,}")),
    ("aws_access_key", re.compile(r"(?:A3T[A-Z0-9]|AKIA|AGPA|AIDA|AROA|AIPA|ANPA|ANVA|ASIA)[A-Z0-9]{16}")),
    ("slack_token", re.compile(r"xox[baprs]-[0-9A-Za-z-]{10,}")),
    ("atlassian_api_token", re.compile(r"ATATT3x[0-9A-Za-z_-]{20,}")),
    ("private_key_block", re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY-----")),
    ("bearer_token_literal", re.compile(r"Authorization[\"']?\s*[:=]\s*[\"']Bearer\s+[A-Za-z0-9._-]{25,}[\"']")),
    (
        "hardcoded_secret_assignment",
        re.compile(
            r"(?i)\b(?:GEMINI_API_KEY|GOOGLE_API_KEY|GITHUB_TOKEN|JIRA_API_TOKEN|"
            r"GROQ_API_KEY|HF_TOKEN|CAUSECALL_SESSION_SECRET|CAUSECALL_REVIEWER_ACCESS_CODE)\b"
            r"\s*[:=]\s*[\"'](?!\$\{)[^\"'\s]{12,}[\"']"
        ),
    ),
    ("organizer_mail_link", re.compile(r"https?://(?:mail\.google\.com|outlook\.(?:live|office)\.com)/[^\s)\"'>]+")),
)

# Known synthetic unit-test canaries in baseline PII tests (eval/, evals/, tests/).
TEST_PATH_PREFIXES = ("eval/", "evals/", "tests/")
ALLOWLISTED_TEST_CANARIES = {
    "sk-" + "abcdefghijklmnopqrstuvwxyz1234567890",
    "sk-" + "abcdefghijklmnopqrstuvwxyz123456",
    "ghp_" + "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef1234",
    "AKIA" + "IOSFODNN7EXAMPLE",
    "-----BEGIN " + "RSA PRIVATE KEY-----",
}


@dataclass
class Finding:
    rule: str
    path: str
    line: int
    severity: str
    message: str


def _git_ls_files(repo_root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=repo_root,
        capture_output=True,
        check=True,
    )
    raw = proc.stdout.decode("utf-8", errors="replace")
    return [entry for entry in raw.split("\x00") if entry]


def _check_license_and_notice(repo_root: Path) -> list[Finding]:
    findings: list[Finding] = []
    license_path = repo_root / "LICENSE"
    notice_path = repo_root / "NOTICE"

    if not license_path.is_file() or not license_path.read_text(encoding="utf-8", errors="replace").strip():
        findings.append(Finding("missing_license", "LICENSE", 0, "ERROR", "LICENSE file is missing or empty"))
    else:
        lic_text = license_path.read_text(encoding="utf-8", errors="replace")
        if "MIT License" not in lic_text and "Permission is hereby granted, free of charge" not in lic_text:
            findings.append(Finding("license_content", "LICENSE", 1, "ERROR", "LICENSE does not contain expected MIT text"))

    if not notice_path.is_file() or not notice_path.read_text(encoding="utf-8", errors="replace").strip():
        findings.append(Finding("missing_notice", "NOTICE", 0, "ERROR", "NOTICE file is missing or empty"))
    else:
        notice_text = notice_path.read_text(encoding="utf-8", errors="replace")
        if "TriagePilot" not in notice_text or "MIT" not in notice_text:
            findings.append(Finding("notice_attribution", "NOTICE", 1, "ERROR", "NOTICE does not preserve upstream TriagePilot MIT attribution"))

    return findings


def _is_binary_bytes(sample: bytes) -> bool:
    return b"\x00" in sample


def _is_allowlisted_canary(rel_path: str, match_text: str) -> bool:
    if not rel_path.startswith(TEST_PATH_PREFIXES):
        return False
    return match_text in ALLOWLISTED_TEST_CANARIES


def scan_repository(repo_root: Path) -> dict[str, object]:
    """Scan tracked repository files and return structured findings without secret values."""
    findings: list[Finding] = _check_license_and_notice(repo_root)
    allowlisted_canaries = 0
    tracked_files = _git_ls_files(repo_root)

    for rel_path in tracked_files:
        norm_path = rel_path.replace("\\", "/")
        if Path(norm_path).name not in ALLOWED_ENV_FILES:
            for rule, path_rx in SENSITIVE_PATH_PATTERNS:
                if path_rx.search(norm_path):
                    findings.append(Finding(rule, norm_path, 0, "ERROR", f"Tracked file matches sensitive path rule '{rule}'"))

        full_path = repo_root / norm_path
        if not full_path.is_file():
            continue

        raw_bytes = full_path.read_bytes()
        if _is_binary_bytes(raw_bytes[:4096]):
            continue

        text = raw_bytes.decode("utf-8", errors="replace")
        for line_no, line in enumerate(text.splitlines(), start=1):
            for rule, pattern in SECRET_PATTERNS:
                for match in pattern.finditer(line):
                    matched_str = match.group(0)
                    if _is_allowlisted_canary(norm_path, matched_str):
                        allowlisted_canaries += 1
                        continue
                    findings.append(
                        Finding(
                            rule=rule,
                            path=norm_path,
                            line=line_no,
                            severity="ERROR",
                            message=f"Matched pattern '{rule}' (value redacted)",
                        )
                    )

    return {
        "schema_version": 1,
        "repo_root": str(repo_root),
        "tracked_files_scanned": len(tracked_files),
        "allowlisted_test_canaries": allowlisted_canaries,
        "findings_count": len(findings),
        "status": "PASS" if not findings else "FAIL",
        "findings": [asdict(item) for item in findings],
    }


def _print_human_report(report: dict[str, object]) -> None:
    print(f"Secret & License Scan: {report['status']}")
    print(f"Tracked files scanned: {report['tracked_files_scanned']}")
    print(f"Allowlisted test canaries: {report['allowlisted_test_canaries']}")
    print(f"Findings: {report['findings_count']}")
    for item in report["findings"]:  # type: ignore[attr-defined]
        loc = f"{item['path']}:{item['line']}" if item["line"] else item["path"]
        print(f"  [{item['severity']}] {loc} ({item['rule']}): {item['message']}")


def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Scan CauseCall git repo for secrets, mail links, and license files.")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT, help="Path to git repository root.")
    parser.add_argument("--json", action="store_true", help="Emit JSON report to stdout.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    report = scan_repository(args.repo_root.resolve())
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        _print_human_report(report)
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
