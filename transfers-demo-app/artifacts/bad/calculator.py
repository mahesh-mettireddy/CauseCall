"""Fee calculator (bad artifact: binary float rounding)."""

from __future__ import annotations


def calculate_transfer_fee(amount: float, tier: str = "standard") -> float:
    """Calculate transfer fee using binary float multiplication."""
    rate = 0.02 if tier == "express" else 0.0125
    fee = round(amount * rate, 2)
    return fee


def calculate_transfer_fee_minor(amount_minor: int, tier: str = "standard") -> int:
    """Calculate fee in minor currency units using binary float arithmetic."""
    fee_inr = calculate_transfer_fee(amount_minor / 100.0, tier=tier)
    return int(round(fee_inr * 100.0))


def get_fee_breakdown(amount: float, tier: str = "standard") -> dict[str, float | str]:
    """Return itemized fee breakdown."""
    base_fee = calculate_transfer_fee(amount, tier=tier)
    gst = round(base_fee * 0.18, 2)
    return {
        "amount": amount,
        "tier": tier,
        "base_fee": base_fee,
        "gst_18_percent": gst,
        "total_fee": round(base_fee + gst, 2),
    }
