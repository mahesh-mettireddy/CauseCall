"""
api/metrics.py
--------------
FastAPI router for telemetry and ROI metrics endpoints.

Exposes two read-only endpoints backed by the in-memory
:class:`~engine.telemetry.TelemetryStore` singleton:

``GET /api/metrics/telemetry``
    Returns the aggregate summary plus the most recent 20 investigation
    snapshots.

``GET /api/metrics/roi``
    Returns aggregate ROI metrics computed across all recorded
    investigations.

Neither endpoint mutates state or makes LLM calls, so no rate limiting is
applied.
"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, Request
from pydantic import BaseModel

from causecall.auth import authenticate_request
from causecall.store import get_state_store
from engine.telemetry import TelemetrySnapshot, compute_roi, get_telemetry_store

logger = logging.getLogger("causecall.api.metrics")

router = APIRouter(prefix="/api/metrics", tags=["metrics"])


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------

class TelemetryResponse(BaseModel):
    """Response body for ``GET /api/metrics/telemetry``.

    Attributes:
        summary:         Aggregate statistics across all investigations.
        recent_snapshots: The last 20 investigation snapshots in reverse
                          chronological order (most recent first).
    """

    summary: dict[str, Any]
    recent_snapshots: list[dict[str, Any]]


class ROIResponse(BaseModel):
    """Response body for ``GET /api/metrics/roi``.

    Attributes:
        total_investigations: Number of investigations contributing to the
                              aggregate.
        aggregate_roi:        Averaged ROI metrics across all investigations.
        per_investigation:    ROI breakdown for each individual investigation.
    """

    total_investigations: int
    aggregate_roi: dict[str, Any]
    per_investigation: list[dict[str, Any]]


# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------

def _aggregate_roi(snapshots: list[TelemetrySnapshot]) -> dict[str, Any]:
    """Compute averaged ROI metrics across *snapshots*.

    Returns an empty dict when there are no snapshots.
    """
    n = len(snapshots)
    if n == 0:
        return {}

    rows = [compute_roi(s) for s in snapshots]

    time_saved_total = sum(r["time_saved_min"] for r in rows)
    cost_total = sum(r["cost_per_investigation_usd"] for r in rows)
    escalations_prevented = sum(1 for r in rows if r["escalation_prevented"])
    annualized_total = sum(r["annualized_hours_saved_per_100_cases"] for r in rows)

    return {
        "avg_time_saved_min": round(time_saved_total / n, 2),
        "total_time_saved_min": round(time_saved_total, 2),
        "avg_cost_per_investigation_usd": round(cost_total / n, 6),
        "total_cost_usd": round(cost_total, 6),
        "escalations_prevented": escalations_prevented,
        "escalations_prevented_pct": round((escalations_prevented / n) * 100.0, 2),
        "avg_annualized_hours_saved_per_100_cases": round(annualized_total / n, 2),
    }


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get(
    "/telemetry",
    response_model=TelemetryResponse,
    summary="Aggregate telemetry summary and recent investigation snapshots.",
    response_description="Summary statistics plus the last 20 investigation snapshots.",
)
async def get_telemetry(request: Request) -> TelemetryResponse:
    """Return aggregate telemetry statistics and recent investigation snapshots.

    The response includes:

    * **summary** — aggregate statistics (avg latency, escalation rate,
      total cost, etc.) across all investigations since process start.
    * **recent_snapshots** — the last 20 investigations in reverse
      chronological order (most recent first), each serialised as a plain
      dict.

    This endpoint is read-only and carries no rate limit.

    Args:
        request: Injected FastAPI ``Request`` object.

    Returns:
        :class:`TelemetryResponse`.
    """
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        cc_store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, cc_store, require_csrf=False, require_reviewer=False)
    store = get_telemetry_store()
    summary = store.summary()
    all_snaps = store.all_snapshots()
    recent = [s.to_dict() for s in reversed(all_snaps[-20:])]
    return TelemetryResponse(summary=summary, recent_snapshots=recent)


@router.get(
    "/roi",
    response_model=ROIResponse,
    summary="Aggregate and per-investigation ROI metrics.",
    response_description="ROI breakdown across all recorded investigations.",
)
async def get_roi(request: Request) -> ROIResponse:
    """Return ROI metrics aggregated across all recorded investigations.

    Each investigation contributes:

    * Minutes of analyst time saved.
    * Whether an escalation was prevented.
    * Projected annualised hours saved (per 100 cases).
    * SLA breach risk band.

    This endpoint is read-only and carries no rate limit.

    Args:
        request: Injected FastAPI ``Request`` object.

    Returns:
        :class:`ROIResponse`.
    """
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        cc_store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, cc_store, require_csrf=False, require_reviewer=False)
    store = get_telemetry_store()
    all_snaps = store.all_snapshots()

    per_investigation = [
        {
            "investigation_id": s.investigation_id,
            **compute_roi(s),
        }
        for s in all_snaps
    ]

    return ROIResponse(
        total_investigations=len(all_snaps),
        aggregate_roi=_aggregate_roi(all_snaps),
        per_investigation=per_investigation,
    )
