"""
engine/pi_harness.py
--------------------
Earendil Pi 1.0 pluggable agent harness.

When PI_HARNESS_ENABLED=true AND the ``pi`` binary is reachable on PATH
(or at PI_BINARY_PATH), reasoning calls are routed through Pi RPC mode.

On Render Free (or any environment without the binary), the harness falls
back transparently to the existing 4-tier ai_runtime failover chain so the
platform never degrades.

Environment variables
~~~~~~~~~~~~~~~~~~~~~
PI_HARNESS_ENABLED   : "true" to activate (default: "false")
PI_BINARY_PATH       : path to pi binary (default: "pi")
PI_RPC_TIMEOUT       : seconds per RPC call (default: 30)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
from typing import Any

logger = logging.getLogger("triagepilot.pi_harness")

__all__ = ["PiHarness", "get_pi_harness"]

_PI_ENABLED = os.getenv("PI_HARNESS_ENABLED", "false").lower() in {"1", "true", "yes"}
_PI_BINARY = os.getenv("PI_BINARY_PATH", "pi")
_PI_RPC_TIMEOUT = float(os.getenv("PI_RPC_TIMEOUT", "30"))


class PiHarness:
    """
    Thin adapter around ``pi --mode rpc``.

    Call :meth:`generate` to route a prompt through Pi.  If Pi is
    unavailable the method delegates to :func:`engine.ai_runtime.get_ai_runtime`
    and returns the result from the existing failover chain.
    """

    def __init__(self) -> None:
        self._pi_available: bool | None = None  # None = unchecked

    def _check_pi(self) -> bool:
        """Return True if the pi binary is available and responds."""
        if self._pi_available is not None:
            return self._pi_available
        if not _PI_ENABLED:
            self._pi_available = False
            return False
        binary = shutil.which(_PI_BINARY) or (_PI_BINARY if os.path.isfile(_PI_BINARY) else None)
        if binary is None:
            logger.info("Pi harness: binary %r not found — using ai_runtime fallback", _PI_BINARY)
            self._pi_available = False
            return False
        self._pi_available = True
        logger.info("Pi harness: binary found at %r", binary)
        return True

    async def generate(
        self,
        prompt: str,
        *,
        operation: str = "pi_generate",
        config: Any = None,
    ) -> str | None:
        """
        Generate a response for *prompt*.

        Returns raw text or None (caller handles deterministic fallback).
        """
        if self._check_pi():
            result = await self._call_pi_rpc(prompt, operation=operation)
            if result is not None:
                return result
            logger.warning("Pi RPC failed for %r — delegating to ai_runtime", operation)

        # Fallback: existing 4-tier failover
        from engine.ai_runtime import get_ai_runtime
        runtime = get_ai_runtime()
        try:
            from google.genai import types as genai_types  # type: ignore[import]
            cfg = config or genai_types.GenerateContentConfig(temperature=0.2)
        except ImportError:
            cfg = config

        model = runtime.status.models[0] if runtime.status.models else "gemini-2.5-flash"
        return await runtime.generate_json_with_tier_fallover(
            model=model,
            prompt=prompt,
            config=cfg,
            operation=operation,
        )

    async def _call_pi_rpc(self, prompt: str, *, operation: str) -> str | None:
        """
        Invoke ``pi --mode rpc`` with the prompt as stdin JSON.

        Pi RPC protocol (headless mode):
          stdin:  {"prompt": "<text>", "stream": false}
          stdout: {"result": "<text>"}  or  {"error": "<msg>"}
        """
        binary = shutil.which(_PI_BINARY) or _PI_BINARY
        payload = json.dumps({"prompt": prompt, "stream": False})

        loop = asyncio.get_running_loop()

        def _run() -> str | None:
            try:
                proc = subprocess.run(
                    [binary, "--mode", "rpc"],
                    input=payload,
                    capture_output=True,
                    text=True,
                    timeout=_PI_RPC_TIMEOUT,
                )
                if proc.returncode != 0:
                    logger.warning("Pi RPC exited %d: %s", proc.returncode, proc.stderr[:200])
                    return None
                data = json.loads(proc.stdout)
                if "error" in data:
                    logger.warning("Pi RPC error: %s", data["error"])
                    return None
                return str(data.get("result", "")) or None
            except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as exc:
                logger.warning("Pi RPC exception (%s): %s", operation, exc)
                return None

        return await loop.run_in_executor(None, _run)

    @property
    def harness_label(self) -> str:
        """Human-readable label for SSE `swarm_progress` events."""
        if self._pi_available is True:
            return f"earendil-pi ({_PI_BINARY})"
        return "ai_runtime (4-tier failover)"


# Module-level singleton
_harness: PiHarness | None = None


def get_pi_harness() -> PiHarness:
    """Return the process-wide :class:`PiHarness` singleton."""
    global _harness
    if _harness is None:
        _harness = PiHarness()
    return _harness
