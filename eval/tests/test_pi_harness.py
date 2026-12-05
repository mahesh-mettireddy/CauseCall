"""Verify legacy engine.pi_harness and engine.adk_orchestration are retired cleanly."""

from __future__ import annotations

import importlib.util


def test_obsolete_pi_and_adk_integrations_retired() -> None:
    assert importlib.util.find_spec("engine.pi_harness") is None
    assert importlib.util.find_spec("engine.adk_orchestration") is None
