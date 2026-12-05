"""Google AI runtime configuration and observable model execution."""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import os
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Optional

from engine.observability import emit_log, increment_metric

logger = logging.getLogger(__name__)


def get_flash_model() -> str:
    """Return the configured fast routing/synthesis model (default: gemini-4-hydrogen)."""
    return (
        os.getenv("GEMINI_TEXT_MODEL")
        or os.getenv("TRIAGEPILOT_FLASH_MODEL")
        or os.getenv("TRIAGEPILOT_MODEL_FLASH")
        or "gemini-4-hydrogen"
    ).strip()


def get_pro_model() -> str:
    """Return the configured deep reasoning/hypothesis model (default: gemini-4-argon)."""
    return (
        os.getenv("GEMINI_PRO_MODEL")
        or os.getenv("TRIAGEPILOT_PRO_MODEL")
        or os.getenv("TRIAGEPILOT_HYPOTHESIS_MODEL")
        or os.getenv("TRIAGEPILOT_MODEL_PRO")
        or "gemini-4-argon"
    ).strip()


def _get_vertex_location() -> str:
    return (os.getenv("GOOGLE_CLOUD_LOCATION") or "global").strip() or "global"


def _get_model_timeout_seconds() -> float:
    raw = (
        os.getenv("CAUSECALL_MODEL_TIMEOUT_SECONDS")
        or os.getenv("TRIAGEPILOT_MODEL_TIMEOUT_SECONDS")
        or "90"
    ).strip()
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 90.0


def build_thinking_config(
    model: str,
    *,
    level: str = "LOW",
    legacy_budget: Optional[int] = None,
) -> Any:
    """Return a model-compatible `types.ThinkingConfig` (thinking_level on Gemini 3/4, thinking_budget on Gemini 2.x)."""
    try:
        from google.genai import types  # type: ignore[import]
    except Exception:
        return None
    if not hasattr(types, "ThinkingConfig"):
        return None
    low_model = (model or "").lower()
    if "gemini-2." in low_model:
        budget = 0 if legacy_budget is None else max(0, int(legacy_budget))
        return types.ThinkingConfig(thinking_budget=budget)
    lvl_name = (level or "LOW").strip().upper()
    if hasattr(types, "ThinkingLevel") and hasattr(types.ThinkingLevel, lvl_name):
        return types.ThinkingConfig(thinking_level=getattr(types.ThinkingLevel, lvl_name))
    return types.ThinkingConfig(thinking_level=lvl_name.lower())


def _candidate_models(requested_model: str) -> list[str]:
    """
    Build a bounded model list starting with `requested_model`.
    Avoid cross-tier fallback multiplication (never auto-escalate Hydrogen -> Argon on error);
    only honor an explicit fallback env override when configured.
    """
    env_fallback = (
        os.getenv("CAUSECALL_FALLBACK_MODEL")
        or os.getenv("TRIAGEPILOT_FALLBACK_MODEL")
        or ""
    ).strip()
    candidates: list[str] = [requested_model]
    if env_fallback and env_fallback not in candidates:
        candidates.append(env_fallback)
    return candidates


_EVAL_BUDGET_LOCK = threading.Lock()
_EVAL_MODEL_CALLS_USED = 0
_PROVIDER_SESSION_CTX: contextvars.ContextVar[Optional[tuple[Any, str]]] = contextvars.ContextVar(
    "causecall_provider_session_ctx",
    default=None,
)


def bind_session_provider_budget(store: Any, session_id: str) -> contextvars.Token[Optional[tuple[Any, str]]]:
    """Bind caller StateStore and session_id to enforce provider limits & kill switch at SDK boundary."""
    return _PROVIDER_SESSION_CTX.set((store, session_id))


def reset_session_provider_budget(token: contextvars.Token[Optional[tuple[Any, str]]]) -> None:
    _PROVIDER_SESSION_CTX.reset(token)


def _is_complex_model(model: str) -> bool:
    low = (model or "").lower()
    return "argon" in low or "-pro" in low or low.endswith("pro")


def _active_runtime_store() -> Any:
    ctx = _PROVIDER_SESSION_CTX.get()
    if ctx is not None and ctx[0] is not None:
        return ctx[0]
    try:
        from causecall.store import _DEFAULT_STORE  # type: ignore[attr-defined]

        return _DEFAULT_STORE
    except Exception:
        return None


def reset_eval_model_calls() -> None:
    """Reset the process-wide evaluation/test model call counter."""
    global _EVAL_MODEL_CALLS_USED
    with _EVAL_BUDGET_LOCK:
        _EVAL_MODEL_CALLS_USED = 0


def get_eval_model_calls_used() -> int:
    """Return how many live model invocations have occurred under the process guard."""
    with _EVAL_BUDGET_LOCK:
        return _EVAL_MODEL_CALLS_USED


def get_eval_model_budget() -> Optional[int]:
    """
    Return the active evaluation-wide model invocation budget (`None` if unrestricted in live service mode).

    Safety rules:
      - Inside pytest (`PYTEST_CURRENT_TEST`), paid model calls default to 0 (`blocked`)
        unless `CAUSECALL_ALLOW_PAID_PYTEST=true`.
      - When `CAUSECALL_EVAL_MODE=true/1` or `CAUSECALL_MAX_EVAL_MODEL_CALLS` is set,
        defaults additional paid allowance to 0 unless explicitly raised with
        `CAUSECALL_ALLOW_PAID_EVAL=true`.
    """
    in_pytest = bool(os.getenv("PYTEST_CURRENT_TEST"))
    allow_pytest = os.getenv("CAUSECALL_ALLOW_PAID_PYTEST", "").strip().lower() in {"1", "true", "yes"}
    if in_pytest and not allow_pytest:
        return 0

    eval_mode = os.getenv("CAUSECALL_EVAL_MODE", "").strip().lower() in {"1", "true", "yes"}
    allow_eval = os.getenv("CAUSECALL_ALLOW_PAID_EVAL", "").strip().lower() in {"1", "true", "yes"}
    raw_max = os.getenv("CAUSECALL_MAX_EVAL_MODEL_CALLS")

    if eval_mode and not allow_eval:
        return 0
    if raw_max is not None and raw_max.strip() != "":
        try:
            limit = max(0, int(raw_max.strip()))
            return limit if (allow_eval or limit == 0 or not eval_mode) else 0
        except ValueError:
            return 0
    if eval_mode:
        return 0
    return None


def _try_reserve_model_call(operation: str, model: str) -> tuple[bool, Optional[str]]:
    """
    Atomically reserve one provider attempt right before SDK execution.

    Enforces (in order):
      1. Evaluation-wide zero/capped model budget (`get_eval_model_budget()`).
      2. Administrator emergency kill switch (`emergency_shutdown`) on durable store.
      3. Per-session durable `reasoning_calls` attempt cap + `argon_calls` complex escalation cap
         for every attempt, retry, and fallback.
    """
    global _EVAL_MODEL_CALLS_USED
    budget = get_eval_model_budget()
    with _EVAL_BUDGET_LOCK:
        if budget is not None and _EVAL_MODEL_CALLS_USED >= budget:
            return False, (
                f"Evaluation model invocation budget ({budget}) exhausted or disabled "
                f"before {operation} on {model}"
            )

    active_store = _active_runtime_store()
    if active_store is not None and hasattr(active_store, "get_runtime_quota_config"):
        try:
            cfg = active_store.get_runtime_quota_config()
            if getattr(cfg, "emergency_shutdown", False):
                return False, f"Provider invocation blocked by emergency kill switch before {operation}"
        except Exception:
            pass

    ctx = _PROVIDER_SESSION_CTX.get()
    if ctx is not None and ctx[0] is not None and ctx[1]:
        store, session_id = ctx
        try:
            store.consume_session_quota(
                session_id,
                reasoning_calls=1,
                argon_calls=1 if _is_complex_model(model) else 0,
            )
        except TypeError:
            pass
        except Exception as exc:
            return False, str(exc)

    with _EVAL_BUDGET_LOCK:
        if budget is not None and _EVAL_MODEL_CALLS_USED >= budget:
            return False, (
                f"Evaluation model invocation budget ({budget}) exhausted or disabled "
                f"before {operation} on {model}"
            )
        _EVAL_MODEL_CALLS_USED += 1
        return True, None


@dataclass(frozen=True)
class AIRuntimeStatus:
    provider: str
    mode: str
    configured: bool
    models: tuple[str, ...]
    fallback_reason: str | None = None


class AIRuntime:
    """One configured Google GenAI client with explicit execution provenance."""

    def __init__(self) -> None:
        self._client: Any = None
        self._status = self._configure()
        self.calls: list[dict[str, Any]] = []

    @staticmethod
    def _configure() -> AIRuntimeStatus:
        use_vertex = os.getenv("GOOGLE_GENAI_USE_VERTEXAI", "").lower() in {"1", "true", "yes"}
        project = os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GCP_PROJECT_ID")
        _ = _get_vertex_location()
        api_key = (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip() or None
        configured_models = (get_flash_model(), get_pro_model())

        if use_vertex and project:
            # Vertex mode is valid only when Application Default Credentials
            # can be discovered.  Do not advertise a live provider when the
            # container merely has a project string but no credential chain.
            try:
                import google.auth  # type: ignore[import]

                google.auth.default(
                    scopes=["https://www.googleapis.com/auth/cloud-platform"]
                )
            except Exception as exc:
                reason = "Vertex AI requested but Application Default Credentials are unavailable"
                logger.warning("%s: %s", reason, type(exc).__name__)
                return AIRuntimeStatus(
                    provider="none",
                    mode="fallback",
                    configured=False,
                    models=(),
                    fallback_reason=reason,
                )
            return AIRuntimeStatus(
                provider="vertex_ai",
                mode="vertex_ai",
                configured=True,
                models=configured_models,
            )
        if api_key:
            return AIRuntimeStatus(
                provider="google_genai",
                mode="api_key",
                configured=True,
                models=configured_models,
            )

        reason = "Set GOOGLE_GENAI_USE_VERTEXAI=true and GOOGLE_CLOUD_PROJECT, or GOOGLE_API_KEY."
        logger.warning("Google AI is not configured; using deterministic fallback. %s", reason)
        return AIRuntimeStatus(
            provider="none",
            mode="fallback",
            configured=False,
            models=(),
            fallback_reason=reason,
        )

    @property
    def status(self) -> AIRuntimeStatus:
        return self._status

    def client(self) -> Any | None:
        if self._client is not None:
            return self._client
        if not self._status.configured:
            return None
        try:
            from google import genai  # type: ignore[import]

            if self._status.mode == "vertex_ai":
                self._client = genai.Client(
                    vertexai=True,
                    project=os.getenv("GOOGLE_CLOUD_PROJECT") or os.getenv("GCP_PROJECT_ID"),
                    location=_get_vertex_location(),
                )
            else:
                api_key = (os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY") or "").strip()
                if not api_key:
                    raise KeyError("GOOGLE_API_KEY / GEMINI_API_KEY")
                self._client = genai.Client(api_key=api_key)
            return self._client
        except (ImportError, KeyError, RuntimeError, ValueError) as exc:
            logger.error("Google AI client initialization failed; switching to fallback: %s", exc)
            self._status = AIRuntimeStatus(
                provider="none",
                mode="fallback",
                configured=False,
                models=(),
                fallback_reason=f"Client initialization failed: {exc}",
            )
            return None

    @staticmethod
    def _extract_usage(response: Any, prompt_text: str, output_text: str, model: str) -> tuple[int, float]:
        usage = getattr(response, "usage_metadata", None)
        in_tok = int(getattr(usage, "prompt_token_count", 0) or 0) if usage else 0
        out_tok = int(getattr(usage, "candidates_token_count", 0) or 0) if usage else 0
        total_tok = int(getattr(usage, "total_token_count", 0) or 0) if usage else 0
        if in_tok <= 0:
            in_tok = max(1, len(prompt_text) // 4)
        if out_tok <= 0:
            out_tok = max(1, len(output_text) // 4)
        if total_tok <= 0:
            total_tok = in_tok + out_tok
        if "pro" in model.lower() or "argon" in model.lower():
            cost = (in_tok * 1.25 + out_tok * 10.0) / 1_000_000.0
        else:
            cost = (in_tok * 0.15 + out_tok * 0.60) / 1_000_000.0
        return total_tok, round(max(cost, 0.0001), 6)

    async def generate_json(
        self,
        *,
        model: str,
        prompt: str,
        config: Any,
        operation: str,
    ) -> str | None:
        max_chars = int(os.getenv("CAUSECALL_MAX_MODEL_INPUT_CHARS") or os.getenv("TRIAGEPILOT_MAX_MODEL_INPUT_CHARS", "12000"))
        bounded_prompt = prompt[:max_chars]
        if len(prompt) > len(bounded_prompt):
            logger.warning("Model input exceeded configured size and was truncated")
        if get_eval_model_budget() == 0:
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": "fallback",
                "latency_ms": 0,
                "tokens": 0,
                "cost_usd": 0.0,
                "outcome": "budget_blocked",
                "fallback_reason": f"Evaluation model invocation budget (0) blocked {operation}",
            })
            increment_metric("model_fallbacks")
            return None
        client = self.client()
        if client is None:
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": "fallback",
                "latency_ms": 0,
                "tokens": 0,
                "cost_usd": 0.0,
                "outcome": "fallback",
                "fallback_reason": self._status.fallback_reason,
            })
            increment_metric("model_fallbacks")
            return None

        loop = asyncio.get_running_loop()
        candidates = _candidate_models(model)
        last_error = "unknown"

        for idx, active_model in enumerate(candidates):
            allowed, budget_reason = _try_reserve_model_call(operation, active_model)
            if not allowed:
                last_error = budget_reason or "Evaluation model invocation budget exhausted"
                self.calls.append({
                    "operation": operation,
                    "model": active_model,
                    "provider": self._status.provider,
                    "mode": "fallback",
                    "latency_ms": 0,
                    "tokens": 0,
                    "cost_usd": 0.0,
                    "outcome": "budget_blocked",
                    "fallback_reason": last_error,
                })
                increment_metric("model_fallbacks")
                return None

            def call(m: str = active_model) -> Any:
                return client.models.generate_content(
                    model=m,
                    contents=bounded_prompt,
                    config=config,
                )

            try:
                started = time.perf_counter()
                response = await asyncio.wait_for(
                    loop.run_in_executor(None, call),
                    timeout=_get_model_timeout_seconds(),
                )
                latency_ms = int((time.perf_counter() - started) * 1000)
                text = getattr(response, "text", None)
                if not isinstance(text, str) or not text.strip():
                    raise ValueError("Model returned an empty response")
                tokens, cost_usd = self._extract_usage(response, bounded_prompt, text, active_model)
                self.calls.append({
                    "operation": operation,
                    "model": active_model,
                    "provider": self._status.provider,
                    "mode": self._status.mode,
                    "latency_ms": latency_ms,
                    "tokens": tokens,
                    "cost_usd": cost_usd,
                    "outcome": "success",
                })
                increment_metric("model_calls")
                increment_metric("model_latency_ms", latency_ms)
                emit_log(
                    logger,
                    "Google AI model call completed",
                    operation=operation,
                    provider=self._status.provider,
                    model=active_model,
                    latency_ms=latency_ms,
                    tokens=tokens,
                    cost_usd=cost_usd,
                    outcome="success",
                )
                return text.strip()
            except Exception as exc:
                raw_err = str(exc).strip() or type(exc).__name__
                last_error = re.sub(r"(?i)(token|key|secret|password)\s*[=:]\s*\S+", r"\1=[REDACTED]", raw_err)[:500]
                is_model_unavailable = any(
                    sig in last_error.lower()
                    for sig in ("404", "not_found", "not found", "retired", "deprecated", "unsupported model")
                )
                if is_model_unavailable and idx + 1 < len(candidates):
                    logger.warning(
                        "Model %s unavailable (%s); routing %s to next-level model %s",
                        active_model,
                        last_error,
                        operation,
                        candidates[idx + 1],
                    )
                    continue
                break

        logger.error("Google AI operation %s failed: %s", operation, last_error)
        self.calls.append({
            "operation": operation,
            "model": model,
            "provider": self._status.provider,
            "mode": "fallback",
            "latency_ms": 0,
            "outcome": "fallback",
            "error": last_error,
            "fallback_reason": f"{operation} failed: {last_error}",
        })
        increment_metric("model_fallbacks")
        emit_log(
            logger,
            "Google AI model call fell back",
            operation=operation,
            provider=self._status.provider,
            model=model,
            outcome="fallback",
            fallback=True,
            error=last_error,
            level=logging.WARNING,
        )
        return None

    async def generate_multimodal_json(
        self,
        *,
        model: str,
        prompt: str,
        image_bytes: bytes,
        mime_type: str = "image/png",
        config: Any,
        operation: str,
    ) -> str | None:
        max_chars = int(os.getenv("CAUSECALL_MAX_MODEL_INPUT_CHARS") or os.getenv("TRIAGEPILOT_MAX_MODEL_INPUT_CHARS", "12000"))
        bounded_prompt = prompt[:max_chars]
        if get_eval_model_budget() == 0:
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": "fallback",
                "latency_ms": 0,
                "tokens": 0,
                "cost_usd": 0.0,
                "outcome": "budget_blocked",
                "fallback_reason": f"Evaluation model invocation budget (0) blocked {operation}",
            })
            increment_metric("model_fallbacks")
            return None
        client = self.client()
        if client is None or not image_bytes:
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": "fallback",
                "latency_ms": 0,
                "outcome": "fallback",
                "fallback_reason": self._status.fallback_reason or "No image bytes or unconfigured client",
            })
            increment_metric("model_fallbacks")
            return None
        allowed, budget_reason = _try_reserve_model_call(operation, model)
        if not allowed:
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": "fallback",
                "latency_ms": 0,
                "tokens": 0,
                "cost_usd": 0.0,
                "outcome": "budget_blocked",
                "fallback_reason": budget_reason,
            })
            increment_metric("model_fallbacks")
            return None

        loop = asyncio.get_running_loop()

        def call() -> Any:
            from google.genai import types  # type: ignore[import]

            image_part = types.Part.from_bytes(data=image_bytes, mime_type=mime_type)
            return client.models.generate_content(
                model=model,
                contents=[image_part, bounded_prompt],
                config=config,
            )

        try:
            started = time.perf_counter()
            response = await asyncio.wait_for(
                loop.run_in_executor(None, call),
                timeout=_get_model_timeout_seconds(),
            )
            latency_ms = int((time.perf_counter() - started) * 1000)
            text = getattr(response, "text", None)
            if not isinstance(text, str) or not text.strip():
                raise ValueError("Model returned an empty multimodal response")
            tokens, cost_usd = self._extract_usage(response, bounded_prompt, text, model)
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": self._status.mode,
                "latency_ms": latency_ms,
                "tokens": tokens,
                "cost_usd": cost_usd,
                "outcome": "success",
            })
            increment_metric("model_calls")
            increment_metric("model_latency_ms", latency_ms)
            emit_log(
                logger,
                "Google AI multimodal model call completed",
                operation=operation,
                provider=self._status.provider,
                model=model,
                latency_ms=latency_ms,
                outcome="success",
            )
            return text.strip()
        except Exception as exc:
            raw_err = str(exc).strip() or type(exc).__name__
            safe_error = re.sub(r"(?i)(token|key|secret|password)\s*[=:]\s*\S+", r"\1=[REDACTED]", raw_err)[:500]
            logger.error("Google AI multimodal operation %s failed: %s", operation, safe_error)
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": self._status.provider,
                "mode": "fallback",
                "latency_ms": 0,
                "outcome": "fallback",
                "error": safe_error,
                "fallback_reason": f"{operation} failed: {safe_error}",
            })
            increment_metric("model_fallbacks")
            return None

    async def generate_json_with_tier_fallover(
        self,
        *,
        model: str,
        prompt: str,
        config: Any,
        operation: str,
    ) -> str | None:
        """
        Delegate purely to configured Gemini SDK calls (no third-party Groq/HF calls
        and never fabricate outputs on provider failure). Returns None if unavailable.
        """
        return await self.generate_json(
            model=model,
            prompt=prompt,
            config=config,
            operation=operation,
        )


_runtime = AIRuntime()


def get_ai_runtime() -> AIRuntime:
    return _runtime

