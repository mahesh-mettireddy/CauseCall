"""
engine/telemetry.py
-------------------
Lightweight telemetry and ROI metrics for TriagePilot investigations.

This module is intentionally pure Python — no LLM calls, no I/O, no
external dependencies beyond the standard library.  It is safe to import
and exercise in unit tests without any environment configuration.

Typical usage::

    store = get_telemetry_store()
    snap = TelemetrySnapshot(
        investigation_id="inv-001",
        ticket_class="payment_dispute",
        trust_score=0.82,
        verdict="ESCALATE",
        wall_ms=3400,
        model_calls=4,
        tokens_used=5200,
        cost_usd=0.0024,
        escalation_prevented=False,
    )
    store.record(snap)
    print(store.summary())
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

__all__ = [
    "TelemetrySnapshot",
    "compute_roi",
    "TelemetryStore",
    "get_telemetry_store",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_TIME_SAVED_ESCALATION_MIN: float = 45.0
"""Minutes saved when an escalation is prevented (baseline analyst effort)."""

_TIME_SAVED_NORMAL_MIN: float = 5.0
"""Minutes saved on a standard triage pass."""


# ---------------------------------------------------------------------------
# Snapshot dataclass
# ---------------------------------------------------------------------------

@dataclass
class TelemetrySnapshot:
    """Immutable record of one completed investigation pipeline run.

    Attributes:
        investigation_id:   Unique identifier of the investigation.
        ticket_class:       Classified category of the support ticket.
        trust_score:        Confidence score in [0, 1] from the trust engine.
        verdict:            Final disposition string, e.g. ``"ESCALATE"`` or
                            ``"AUTO_RESOLVE"``.
        wall_ms:            Total end-to-end pipeline latency in milliseconds.
        model_calls:        Number of LLM calls made during the investigation.
        tokens_used:        Total tokens consumed across all model calls.
        cost_usd:           Estimated USD cost of all model calls.
        escalation_prevented: Whether the investigation prevented a human
                              escalation.
        time_saved_minutes: Minutes of analyst time saved; computed
                            automatically if not supplied.
        created_at:         ISO-8601 UTC timestamp; set automatically if
                            not supplied.
    """

    investigation_id: str
    ticket_class: str
    trust_score: float
    verdict: str
    wall_ms: int
    model_calls: int
    tokens_used: int
    cost_usd: float
    escalation_prevented: bool
    time_saved_minutes: float = field(init=False)
    created_at: str = field(init=False)

    # Support optional overrides for testing
    _time_saved_override: float | None = field(default=None, repr=False, compare=False)
    _created_at_override: str | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.time_saved_minutes = (
            self._time_saved_override
            if self._time_saved_override is not None
            else (_TIME_SAVED_ESCALATION_MIN if self.escalation_prevented else _TIME_SAVED_NORMAL_MIN)
        )
        self.created_at = (
            self._created_at_override
            if self._created_at_override is not None
            else datetime.now(timezone.utc).isoformat()
        )

    def to_dict(self) -> dict[str, Any]:
        """Serialise the snapshot to a plain dict suitable for JSON output."""
        return {
            "investigation_id": self.investigation_id,
            "ticket_class": self.ticket_class,
            "trust_score": self.trust_score,
            "verdict": self.verdict,
            "wall_ms": self.wall_ms,
            "model_calls": self.model_calls,
            "tokens_used": self.tokens_used,
            "cost_usd": self.cost_usd,
            "escalation_prevented": self.escalation_prevented,
            "time_saved_minutes": self.time_saved_minutes,
            "created_at": self.created_at,
        }


# ---------------------------------------------------------------------------
# ROI computation
# ---------------------------------------------------------------------------

def _sla_breach_risk(trust_score: float) -> str:
    """Map a trust score to a three-band SLA breach risk label.

    Parameters
    ----------
    trust_score:
        Float in [0, 1].  Higher means more confident / lower risk.

    Returns
    -------
    "LOW" | "MEDIUM" | "HIGH"
    """
    if trust_score >= 0.75:
        return "LOW"
    if trust_score >= 0.45:
        return "MEDIUM"
    return "HIGH"


def compute_roi(snapshot: TelemetrySnapshot) -> dict[str, Any]:
    """Compute ROI metrics for a single investigation snapshot.

    All calculations are deterministic and require no external calls.

    Parameters
    ----------
    snapshot:
        A completed :class:`TelemetrySnapshot`.

    Returns
    -------
    dict with keys:

    * ``time_saved_min`` — analyst minutes saved for this investigation.
    * ``cost_per_investigation_usd`` — total LLM cost for this investigation.
    * ``escalation_prevented`` — whether an escalation was avoided.
    * ``annualized_hours_saved_per_100_cases`` — projected annual hours saved
      assuming this investigation's time-saving rate scales to 100 cases/year.
    * ``sla_breach_risk`` — ``"LOW"`` / ``"MEDIUM"`` / ``"HIGH"`` based on
      trust score.
    """
    annualized = (snapshot.time_saved_minutes * 100) / 60.0  # minutes → hours, × 100 cases
    return {
        "time_saved_min": round(snapshot.time_saved_minutes, 2),
        "cost_per_investigation_usd": round(snapshot.cost_usd, 6),
        "escalation_prevented": snapshot.escalation_prevented,
        "annualized_hours_saved_per_100_cases": round(annualized, 2),
        "sla_breach_risk": _sla_breach_risk(snapshot.trust_score),
    }


# ---------------------------------------------------------------------------
# In-memory store
# ---------------------------------------------------------------------------

class TelemetryStore:
    """Thread-safe in-memory store for :class:`TelemetrySnapshot` records.

    Records are appended in call order.  The store is intentionally
    non-persistent — it lives for the lifetime of the process and resets on
    restart.  Persistence can be layered on top via :meth:`all_snapshots`.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._snapshots: list[TelemetrySnapshot] = []

    def record(self, snapshot: TelemetrySnapshot) -> None:
        """Append *snapshot* to the store.

        Parameters
        ----------
        snapshot:
            A completed :class:`TelemetrySnapshot`.
        """
        with self._lock:
            self._snapshots.append(snapshot)

    def all_snapshots(self) -> list[TelemetrySnapshot]:
        """Return a shallow copy of all recorded snapshots in insertion order."""
        with self._lock:
            return list(self._snapshots)

    def summary(self) -> dict[str, Any]:
        """Return aggregate statistics across all recorded snapshots.

        Returns
        -------
        dict with keys:

        * ``total_investigations`` — count of recorded snapshots.
        * ``avg_latency_ms`` — mean wall-clock latency in milliseconds.
        * ``escalations_prevented_pct`` — percentage of investigations that
          prevented an escalation.
        * ``avg_time_saved_min`` — mean analyst minutes saved per
          investigation.
        * ``total_cost_usd`` — cumulative LLM spend across all investigations.
        * ``avg_roi`` — dict of average ROI metrics (same keys as
          :func:`compute_roi`).
        """
        with self._lock:
            snaps = list(self._snapshots)

        n = len(snaps)
        if n == 0:
            return {
                "total_investigations": 0,
                "avg_latency_ms": 0.0,
                "escalations_prevented_pct": 0.0,
                "avg_time_saved_min": 0.0,
                "total_cost_usd": 0.0,
                "avg_roi": {},
            }

        avg_latency = sum(s.wall_ms for s in snaps) / n
        escalations_prevented = sum(1 for s in snaps if s.escalation_prevented)
        escalations_pct = (escalations_prevented / n) * 100.0
        avg_time_saved = sum(s.time_saved_minutes for s in snaps) / n
        total_cost = sum(s.cost_usd for s in snaps)

        roi_rows = [compute_roi(s) for s in snaps]
        avg_roi: dict[str, Any] = {
            "avg_time_saved_min": round(
                sum(r["time_saved_min"] for r in roi_rows) / n, 2
            ),
            "avg_cost_per_investigation_usd": round(total_cost / n, 6),
            "escalations_prevented_pct": round(escalations_pct, 2),
            "avg_annualized_hours_saved_per_100_cases": round(
                sum(r["annualized_hours_saved_per_100_cases"] for r in roi_rows) / n, 2
            ),
        }

        return {
            "total_investigations": n,
            "avg_latency_ms": round(avg_latency, 2),
            "escalations_prevented_pct": round(escalations_pct, 2),
            "avg_time_saved_min": round(avg_time_saved, 2),
            "total_cost_usd": round(total_cost, 6),
            "avg_roi": avg_roi,
        }


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------

_store_lock = threading.Lock()
_telemetry_store: TelemetryStore | None = None


def get_telemetry_store() -> TelemetryStore:
    """Return the process-global :class:`TelemetryStore` singleton.

    Thread-safe; the singleton is created on first call.
    """
    global _telemetry_store
    if _telemetry_store is None:
        with _store_lock:
            if _telemetry_store is None:
                _telemetry_store = TelemetryStore()
    return _telemetry_store
