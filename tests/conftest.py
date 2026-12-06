"""Pytest safety guard preventing accidental paid Vertex/Gemini model API calls."""

from __future__ import annotations

import os
import pytest


@pytest.fixture(autouse=True)
def _block_accidental_paid_eval_calls(monkeypatch: pytest.MonkeyPatch):
    """Enforce zero paid model budget during automated tests unless explicitly authorized."""
    if os.getenv("CAUSECALL_ALLOW_PAID_PYTEST", "").strip().lower() not in {"1", "true", "yes"}:
        monkeypatch.setenv("CAUSECALL_EVAL_MODE", "1")
        monkeypatch.setenv("CAUSECALL_MAX_EVAL_MODEL_CALLS", "0")
    yield
