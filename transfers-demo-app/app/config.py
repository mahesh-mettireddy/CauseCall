"""TransfersDemoApp - Core Application Configuration."""

from __future__ import annotations

import os
from pathlib import Path
from pydantic import BaseModel


_SERVICE_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseModel):
    app_name: str = "TransfersDemoApp"
    version: str = "1.5.0"
    environment: str = "production"

    # Currency and Limits
    base_currency: str = "INR"
    daily_transfer_limit: float = 100000.00

    # Cutoff Configuration (IST Cutoff: 16:00:00)
    cutoff_hour_ist: int = 16
    cutoff_minute_ist: int = 0

    # Downstream Gateway Timeouts
    http_timeout_seconds: float = 15.0
    cbs_gateway_url: str = "https://cbs.internal.bank.org/v2"
    sms_gateway_url: str = "https://sms-gw.internal.bank.org/api/v1/send"
    sms_max_retries: int = 0


settings = Settings()


def get_service_root() -> Path:
    return _SERVICE_ROOT


def get_sqlite_path() -> Path:
    raw = os.environ.get("SANDBOX_SQLITE_PATH", "").strip()
    if raw:
        return Path(raw)
    return _SERVICE_ROOT / "data" / "sandbox_ledger.db"


def get_logs_path() -> Path:
    raw = os.environ.get("SANDBOX_LOGS_PATH", "").strip()
    if raw:
        return Path(raw)
    return _SERVICE_ROOT / "data" / "sandbox_logs.jsonl"


def get_default_artifact() -> str:
    raw = os.environ.get("SANDBOX_DEFAULT_ARTIFACT", "bad").strip().lower()
    return raw if raw in ("bad", "fixed") else "bad"


def get_shared_secret() -> str:
    return os.environ.get("SANDBOX_SHARED_SECRET", "").strip()
