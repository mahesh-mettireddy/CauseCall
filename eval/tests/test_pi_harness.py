"""
eval/tests/test_pi_harness.py
-----------------------------
Tests for legacy engine/pi_harness.py (if retained).
Skips cleanly if pi_harness has been retired/removed.
"""

from __future__ import annotations

import pytest

try:
    from engine.pi_harness import PiHarness, get_pi_harness
except ImportError:
    PiHarness = None
    get_pi_harness = None


def test_pi_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    if PiHarness is None:
        pytest.skip("engine.pi_harness has been retired / removed")
    monkeypatch.setenv("PI_HARNESS_ENABLED", "false")
    h = PiHarness()
    assert h._check_pi() is False
    assert "ai_runtime" in h.harness_label


def test_pi_enabled_but_binary_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    if PiHarness is None:
        pytest.skip("engine.pi_harness has been retired / removed")
    monkeypatch.setenv("PI_HARNESS_ENABLED", "true")
    monkeypatch.setenv("PI_BINARY_PATH", "/nonexistent/pi-binary-xyz")
    h = PiHarness()
    assert h._check_pi() is False
    assert "ai_runtime" in h.harness_label


def test_singleton() -> None:
    if get_pi_harness is None:
        pytest.skip("engine.pi_harness has been retired / removed")
    a = get_pi_harness()
    b = get_pi_harness()
    assert a is b


def test_harness_label_is_string() -> None:
    if PiHarness is None:
        pytest.skip("engine.pi_harness has been retired / removed")
    h = PiHarness()
    assert isinstance(h.harness_label, str)
    assert len(h.harness_label) > 0
