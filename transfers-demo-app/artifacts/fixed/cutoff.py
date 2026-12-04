"""Cutoff window validator (fixed artifact: evaluates 16:00 in Asia/Kolkata IST)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional
from zoneinfo import ZoneInfo

IST_ZONE = ZoneInfo("Asia/Kolkata")


class CutoffExceededException(Exception):
    """Raised when a same-day transfer is submitted at or after 16:00 IST."""


def validate_transfer_cutoff(request_timestamp: Optional[datetime] = None) -> bool:
    """Validate cutoff before 16:00 IST (Asia/Kolkata) per SOP DOC-CUTOFF-01."""
    current_time = request_timestamp or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        utc_time = current_time.replace(tzinfo=timezone.utc)
    else:
        utc_time = current_time.astimezone(timezone.utc)

    ist_time = utc_time.astimezone(IST_ZONE)
    if ist_time.hour >= 16:
        raise CutoffExceededException(
            f"Transfer rejected: daily cutoff 16:00 IST exceeded (evaluated IST time: {ist_time.strftime('%H:%M:%S %Z')})"
        )
    return True


def is_cutoff_passed(request_time: Optional[datetime] = None) -> bool:
    """Return True when the cutoff check rejects the timestamp."""
    try:
        return not validate_transfer_cutoff(request_time)
    except CutoffExceededException:
        return True
