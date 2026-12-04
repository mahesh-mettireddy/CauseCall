"""Daily transfer limit validator (fixed artifact: permits exact boundary <= INR 1,00,000.00)."""

from __future__ import annotations

DAILY_TRANSFER_LIMIT = 100000.00
DAILY_TRANSFER_LIMIT_MINOR = 10_000_000


class DailyLimitExceededException(Exception):
    """Raised when transfer exceeds daily permissible cap."""


def check_daily_limit(transfer_amount: float, current_daily_total: float = 0.0) -> bool:
    """Validate daily limit per Risk Policy DOC-LIMITS-01 (INR 1,00,000.00 allowed)."""
    projected_total = current_daily_total + transfer_amount

    if transfer_amount > DAILY_TRANSFER_LIMIT:
        raise DailyLimitExceededException(
            f"Daily limit of INR {DAILY_TRANSFER_LIMIT:,.2f} exceeded for request of INR {transfer_amount:,.2f}"
        )

    if projected_total > DAILY_TRANSFER_LIMIT:
        raise DailyLimitExceededException(
            f"Daily cumulative limit of INR {DAILY_TRANSFER_LIMIT:,.2f} exceeded. Projected total: INR {projected_total:,.2f}"
        )

    return True


def get_remaining_daily_limit(current_daily_total: float) -> float:
    """Return remaining daily allowance."""
    return max(0.0, DAILY_TRANSFER_LIMIT - current_daily_total)
