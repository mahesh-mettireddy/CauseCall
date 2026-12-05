"""Google AI runtime configuration and observable model execution."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from engine.observability import emit_log, increment_metric

logger = logging.getLogger(__name__)


def get_flash_model() -> str:
    """Return the configured fast routing/synthesis model (default: gemini-2.5-flash)."""
    return (
        os.getenv("GEMINI_TEXT_MODEL")
        or os.getenv("TRIAGEPILOT_FLASH_MODEL")
        or os.getenv("TRIAGEPILOT_MODEL_FLASH")
        or "gemini-2.5-flash"
    ).strip()


def get_pro_model() -> str:
    """Return the configured deep reasoning/hypothesis model (default: gemini-2.5-pro)."""
    return (
        os.getenv("GEMINI_PRO_MODEL")
        or os.getenv("TRIAGEPILOT_PRO_MODEL")
        or os.getenv("TRIAGEPILOT_HYPOTHESIS_MODEL")
        or os.getenv("TRIAGEPILOT_MODEL_PRO")
        or "gemini-2.5-pro"
    ).strip()


def _candidate_models(requested_model: str) -> list[str]:
    """
    Build an ordered chain of candidate models starting with `requested_model`,
    followed by any configured fallback model (`TRIAGEPILOT_FALLBACK_MODEL`)
    and next-level active Gemini models so version transitions or retirements
    route seamlessly without service interruption.
    """
    env_fallback = (os.getenv("TRIAGEPILOT_FALLBACK_MODEL") or "").strip()
    candidates: list[str] = [requested_model]
    if env_fallback and env_fallback not in candidates:
        candidates.append(env_fallback)
    low = requested_model.lower()
    next_level = (
        [get_flash_model(), "gemini-2.5-flash", "gemini-2.0-flash"]
        if "pro" in low
        else ["gemini-2.0-flash", "gemini-2.5-pro"]
    )
    for m in next_level:
        if m and m not in candidates:
            candidates.append(m)
    return candidates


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
        location = os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1")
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
                    location=os.getenv("GOOGLE_CLOUD_LOCATION", "us-central1"),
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
        if "pro" in model.lower():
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
        bounded_prompt = prompt[: int(os.getenv("TRIAGEPILOT_MAX_MODEL_INPUT_CHARS", "12000"))]
        if len(prompt) > len(bounded_prompt):
            logger.warning("Model input exceeded configured size and was truncated")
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
                    timeout=float(os.getenv("TRIAGEPILOT_MODEL_TIMEOUT_SECONDS", "25")),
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
        bounded_prompt = prompt[: int(os.getenv("TRIAGEPILOT_MAX_MODEL_INPUT_CHARS", "12000"))]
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
                timeout=float(os.getenv("TRIAGEPILOT_MODEL_TIMEOUT_SECONDS", "25")),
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
        4-tier descending failover for text-based JSON generation:
        1. Gemini 2.5 Flash (via generate_json)
        2. Hugging Face Inference Router (HF_TOKEN env var)
        3. Groq OpenAI-compatible API (GROQ_API_KEY env var)
        4. Returns None → caller synthesises deterministic fallback

        Only tiers with credentials present are attempted.
        """
        # Tier 1: Google Gemini (existing path)
        gemini_result = await self.generate_json(
            model=model, prompt=prompt, config=config, operation=operation
        )
        if gemini_result is not None:
            return gemini_result

        # Tier 2: Hugging Face Inference Router
        hf_token = (os.getenv("HF_TOKEN") or os.getenv("HUGGINGFACE_TOKEN") or "").strip()
        if hf_token:
            hf_model = (os.getenv("HF_MODEL") or "Qwen/Qwen2.5-72B-Instruct").strip()
            hf_result = await self._call_openai_compat(
                endpoint="https://router.huggingface.co/v1/chat/completions",
                token=hf_token,
                model=hf_model,
                provider_name="huggingface",
                operation=operation,
                prompt=prompt,
            )
            if hf_result is not None:
                return hf_result

        # Tier 3: Groq
        groq_key = (os.getenv("GROQ_API_KEY") or "").strip()
        if groq_key:
            groq_result = await self._call_openai_compat(
                endpoint="https://api.groq.com/openai/v1/chat/completions",
                token=groq_key,
                model="llama-3.3-70b-versatile",
                provider_name="groq",
                operation=operation,
                prompt=prompt,
            )
            if groq_result is not None:
                return groq_result

        # Tier 4: caller handles deterministic fallback
        return None

    async def _call_openai_compat(
        self,
        *,
        endpoint: str,
        token: str,
        model: str,
        provider_name: str,
        operation: str,
        prompt: str,
        timeout: float = 20.0,
    ) -> str | None:
        """Call any OpenAI-compatible chat endpoint, return raw text or None."""
        bounded_prompt = prompt[: int(os.getenv("TRIAGEPILOT_MAX_MODEL_INPUT_CHARS", "12000"))]
        payload = {
            "model": model,
            "temperature": 0.2,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are TriagePilot, an enterprise incident analyst. "
                        "Return ONLY valid JSON matching the requested schema. No markdown fences."
                    ),
                },
                {"role": "user", "content": bounded_prompt},
            ],
        }
        if provider_name == "groq":
            payload["response_format"] = {"type": "json_object"}

        try:
            started = time.perf_counter()
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.post(
                    endpoint,
                    headers={
                        "Authorization": f"Bearer {token}",
                        "Content-Type": "application/json",
                    },
                    json=payload,
                )
            latency_ms = int((time.perf_counter() - started) * 1000)
            if resp.status_code != 200:
                logger.warning(
                    "[%s] HTTP %d on operation %s", provider_name, resp.status_code, operation
                )
                self.calls.append({
                    "operation": operation,
                    "model": model,
                    "provider": provider_name,
                    "mode": provider_name,
                    "latency_ms": latency_ms,
                    "outcome": "error",
                    "error": f"HTTP {resp.status_code}",
                })
                increment_metric("model_fallbacks")
                return None

            data = resp.json()
            text = data.get("choices", [{}])[0].get("message", {}).get("content", "").strip()
            if not text:
                raise ValueError("empty response content")

            tokens = data.get("usage", {}).get("total_tokens", max(1, len(text) // 4))
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": provider_name,
                "mode": provider_name,
                "latency_ms": latency_ms,
                "tokens": tokens,
                "cost_usd": 0.0,  # free-tier inference providers
                "outcome": "success",
            })
            increment_metric("model_calls")
            emit_log(
                logger,
                f"{provider_name} call completed",
                operation=operation,
                provider=provider_name,
                model=model,
                latency_ms=latency_ms,
                outcome="success",
            )
            return text
        except Exception as exc:
            safe_err = re.sub(
                r"(?i)(token|key|secret|password)\s*[=:]\s*\S+", r"\1=[REDACTED]", str(exc)
            )[:300]
            logger.warning("[%s] operation %s failed: %s", provider_name, operation, safe_err)
            self.calls.append({
                "operation": operation,
                "model": model,
                "provider": provider_name,
                "mode": provider_name,
                "latency_ms": 0,
                "outcome": "fallback",
                "error": safe_err,
            })
            increment_metric("model_fallbacks")
            return None


_runtime = AIRuntime()


def get_ai_runtime() -> AIRuntime:
    return _runtime

