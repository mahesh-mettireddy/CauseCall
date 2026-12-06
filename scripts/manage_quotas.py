#!/usr/bin/env python3
"""Administrator CLI for reading and updating CauseCall runtime quotas without redeployment.

Supports two transport modes:
  1. Direct Firestore mode (`--project causecall`, default): uses Application Default Credentials
     to read/update `config/runtime_quotas`, inspect `quota_daily/{day_utc}`, and inspect
     active `voice_leases` while preserving all historical consumption and audit history.
  2. Authenticated HTTPS mode (`--url https://...`): calls `GET/POST /api/admin/quotas` using
     `CAUSECALL_ADMIN_TOKEN` / `CAUSECALL_A2A_TOKEN` (from `--token` or environment).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from causecall.contracts import RuntimeQuotaUpdateRequest  # noqa: E402
from causecall.store import FirestoreStateStore  # noqa: E402

PRESETS: dict[str, dict[str, Any]] = {
    "testing": {
        "daily_visitor_sessions_limit": 200,
        "concurrent_sessions_limit": 12,
        "concurrent_voice_sessions_limit": 4,
        "voice_seconds_per_session_limit": 600,
        "daily_voice_seconds_limit": 7200,
        "turns_per_session_limit": 40,
        "reasoning_attempts_per_session_limit": 12,
        "complex_escalations_per_session_limit": 3,
        "voice_enabled": True,
        "emergency_shutdown": False,
        "note": "Temporary generous testing & demo-recording allowance",
    },
    "sustainable": {
        "daily_visitor_sessions_limit": 30,
        "concurrent_sessions_limit": 4,
        "concurrent_voice_sessions_limit": 2,
        "voice_seconds_per_session_limit": 300,
        "daily_voice_seconds_limit": 3600,
        "turns_per_session_limit": 20,
        "reasoning_attempts_per_session_limit": 5,
        "complex_escalations_per_session_limit": 1,
        "voice_enabled": True,
        "emergency_shutdown": False,
        "note": "Sustainable public production quotas",
    },
    "lockdown": {
        "voice_enabled": False,
        "emergency_shutdown": True,
        "note": "Emergency administrator kill switch activated",
    },
}


def _parse_bool_flag(raw: str | None) -> bool | None:
    if raw is None:
        return None
    val = raw.strip().lower()
    if val in {"1", "true", "yes", "on"}:
        return True
    if val in {"0", "false", "no", "off"}:
        return False
    raise ValueError(f"Invalid boolean flag '{raw}' (expected true/false/on/off)")


def build_update(args: argparse.Namespace) -> RuntimeQuotaUpdateRequest | None:
    patch: dict[str, Any] = {}
    if args.preset:
        patch.update(PRESETS[args.preset])
    mapping = {
        "daily_visitor_sessions_limit": args.daily_sessions,
        "concurrent_sessions_limit": args.concurrent_sessions,
        "concurrent_voice_sessions_limit": args.concurrent_voice,
        "voice_seconds_per_session_limit": args.voice_seconds_per_session,
        "daily_voice_seconds_limit": args.daily_voice_seconds,
        "turns_per_session_limit": args.turns,
        "reasoning_attempts_per_session_limit": args.reasoning_attempts,
        "complex_escalations_per_session_limit": args.complex_escalations,
        "note": args.note,
    }
    for k, v in mapping.items():
        if v is not None:
            patch[k] = v
    v_flag = _parse_bool_flag(args.voice_enabled)
    if v_flag is not None:
        patch["voice_enabled"] = v_flag
    s_flag = _parse_bool_flag(args.emergency_shutdown)
    if s_flag is not None:
        patch["emergency_shutdown"] = s_flag
    if not patch:
        return None
    return RuntimeQuotaUpdateRequest(**patch)


def main() -> int:
    parser = argparse.ArgumentParser(description="Manage CauseCall durable runtime quotas.")
    parser.add_argument("--project", default=os.getenv("FIRESTORE_PROJECT") or os.getenv("GOOGLE_CLOUD_PROJECT") or "causecall")
    parser.add_argument("--url", default="", help="Optional CauseCall HTTPS base URL (uses /api/admin/quotas instead of direct Firestore).")
    parser.add_argument("--token", default="", help="Optional admin Bearer token for --url mode.")
    parser.add_argument("--preset", choices=sorted(PRESETS.keys()))
    parser.add_argument("--daily-sessions", type=int)
    parser.add_argument("--concurrent-sessions", type=int)
    parser.add_argument("--concurrent-voice", type=int)
    parser.add_argument("--voice-seconds-per-session", type=int)
    parser.add_argument("--daily-voice-seconds", type=int)
    parser.add_argument("--turns", type=int)
    parser.add_argument("--reasoning-attempts", type=int)
    parser.add_argument("--complex-escalations", type=int)
    parser.add_argument("--voice-enabled", type=str)
    parser.add_argument("--emergency-shutdown", type=str)
    parser.add_argument("--note", type=str)
    parser.add_argument("--updated-by", default="admin_cli")
    args = parser.parse_args()

    update_req = build_update(args)

    if args.url:
        import httpx

        token = (args.token or os.getenv("CAUSECALL_ADMIN_TOKEN") or os.getenv("CAUSECALL_A2A_TOKEN") or "").strip()
        if not token:
            print("Error: --token or CAUSECALL_ADMIN_TOKEN / CAUSECALL_A2A_TOKEN is required for --url mode.", file=sys.stderr)
            return 2
        headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
        base = args.url.rstrip("/")
        with httpx.Client(base_url=base, timeout=20.0) as client:
            if update_req is not None:
                resp = client.post("/api/admin/quotas", headers=headers, json=update_req.model_dump(exclude_none=True))
            else:
                resp = client.get("/api/admin/quotas", headers=headers)
            if resp.status_code != 200:
                print(f"HTTP {resp.status_code}: {resp.text}", file=sys.stderr)
                return 1
            print(json.dumps(resp.json(), indent=2))
        return 0

    store = FirestoreStateStore(project=args.project)
    if not store.ready:
        print(f"Error: Firestore unavailable ({store.error})", file=sys.stderr)
        return 1
    if update_req is not None:
        cfg = store.update_runtime_quota_config(update_req, updated_by=args.updated_by)
    else:
        cfg = store.get_runtime_quota_config()
    print(
        json.dumps(
            {
                "config": cfg.model_dump(mode="json"),
                "daily_usage": store.get_daily_usage(),
                "active_voice_leases": store.count_active_voice_leases(),
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
