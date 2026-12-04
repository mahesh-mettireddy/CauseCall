"""
Tests for engine/pi_harness.py

Covers:
  - Pi disabled by default → ai_runtime fallback label
  - Pi binary not found → fallback
  - Singleton getter
"""

from __future__ import annotations

import pytest
from engine.pi_harness import PiHarness, get_pi_harness


def test_pi_disabled_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PI_HARNESS_ENABLED", "false")
    h = PiHarness()
    assert h._check_pi() is False
    assert "ai_runtime" in h.harness_label


def test_pi_enabled_but_binary_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PI_HARNESS_ENABLED", "true")
    monkeypatch.setenv("PI_BINARY_PATH", "/nonexistent/pi-binary-xyz")
    h = PiHarness()
    assert h._check_pi() is False
    assert "ai_runtime" in h.harness_label


def test_singleton() -> None:
    a = get_pi_harness()
    b = get_pi_harness()
    assert a is b


def test_harness_label_is_string() -> None:
    h = PiHarness()
    assert isinstance(h.harness_label, str)
    assert len(h.harness_label) > 0
