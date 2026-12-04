"""Fee calculator (fixed artifact: Decimal arithmetic with ROUND_HALF_UP)."""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP


def calculate_transfer_fee(amount: float, tier: str = "standard") -> float:
    """Calculate transfer fee using exact Decimal arithmetic per DOC-FEES-01."""
    rate = Decimal("0.02") if tier == "express" else Decimal("0.0125")
    fee_dec = (Decimal(str(amount)) * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return float(fee_dec)


def calculate_transfer_fee_minor(amount_minor: int, tier: str = "standard") -> int:
    """Calculate fee in minor currency units using exact Decimal arithmetic."""
    rate = Decimal("0.02") if tier == "express" else Decimal("0.0125")
    fee_minor = (Decimal(amount_minor) * rate).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(fee_minor)


def get_fee_breakdown(amount: float, tier: str = "standard") -> dict[str, float | str]:
    """Return itemized Decimal fee breakdown."""
    base_fee_dec = Decimal(str(calculate_transfer_fee(amount, tier=tier)))
    gst_dec = (base_fee_dec * Decimal("0.18")).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    total_dec = (base_fee_dec + gst_dec).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return {
        "amount": amount,
        "tier": tier,
        "base_fee": float(base_fee_dec),
        "gst_18_percent": float(gst_dec),
        "total_fee": float(total_dec),
    }
