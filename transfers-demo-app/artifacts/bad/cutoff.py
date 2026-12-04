"""Cutoff window validator (bad artifact: compares UTC hour instead of IST)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional


class CutoffExceededException(Exception):
    """Raised when a same-day transfer is submitted past the daily cutoff."""


def validate_transfer_cutoff(request_timestamp: Optional[datetime] = None) -> bool:
    """Validate cutoff before 16:00 (DEFECT: evaluates UTC hour instead of Asia/Kolkata)."""
    current_time = request_timestamp or datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        utc_time = current_time.replace(tzinfo=timezone.utc)
    else:
        utc_time = current_time.astimezone(timezone.utc)

    # Defect: compares UTC hour directly to 16 instead of converting to Asia/Kolkata.
    if utc_time.hour >= 16:
        raise CutoffExceededException(
            f"Transfer rejected: cutoff time 16:00 exceeded (evaluated utc hour: {utc_time.hour})"
        )
    return True


def is_cutoff_passed(request_time: Optional[datetime] = None) -> bool:
    """Return True when the cutoff check rejects the timestamp."""
    try:
        return not validate_transfer_cutoff(request_time)
    except CutoffExceededException:
        return True
