"""
engine/pii_guard.py
-------------------
Zero-trust PII & secrets scrubber.

Architecture
~~~~~~~~~~~~
Two-pass design for speed vs. accuracy:

Pass 1 — Fast regex (always runs, zero deps):
  Covers emails, phones, credit-cards, API keys, JWTs, AWS keys,
  private-key headers, internal IPs, and all patterns from masking.py.

Pass 2 — Microsoft Presidio NLP (optional, lazy-loaded):
  Activated only when ``presidio-analyzer`` and spaCy ``en_core_web_sm``
  are installed *and* the model loads successfully.  Falls back cleanly
  when unavailable so tests run without the heavy NLP stack.

Usage::

    guard = PIIGuard()
    result = guard.scrub("My API key is sk-abc123, email me at foo@bar.com")
    print(result.scrubbed_text)   # "My API key is [API_KEY], email me at [EMAIL]"
    print(result.total_masked)    # 2
"""

from __future__ import annotations

import hashlib
import ipaddress
import logging
import re
import threading
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger("triagepilot.pii_guard")

__all__ = ["ScrubResult", "PIIGuard", "get_pii_guard"]

# ---------------------------------------------------------------------------
# Fast regex patterns  (order matters — more specific first)
# ---------------------------------------------------------------------------
_FAST_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    # JWT (3-part base64url)
    (re.compile(
        r"eyJ[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]+\.[A-Za-z0-9\-_]*"
    ), "[JWT_REDACTED]"),

    # Generic API / secret keys: Google AIza, GitHub PAT, sk-, pk-, rk-, ghp_, ghs_, glpat-, xoxb-, xoxp-
    (re.compile(
        r"\bAIza[0-9A-Za-z\-_]{20,}"
        r"|\bgithub_pat_[A-Za-z0-9_]{20,}"
        r"|\b(?:sk|pk|rk)-[A-Za-z0-9\-_]{20,}"
        r"|\bgh[pousr]_[A-Za-z0-9]{20,}"
        r"|\bglpat-[A-Za-z0-9\-_]{20,}"
        r"|\bxox[bpoa]-[A-Za-z0-9\-]{10,}"
    ), "[API_KEY]"),

    # HTTP Authorization Bearer/Basic headers
    (re.compile(
        r"(?i)\bAuthorization\s*[:=]\s*(?:Bearer|Basic)\s+[A-Za-z0-9\-_.+/=]{8,}"
    ), "Authorization: [REDACTED]"),

    # AWS access key
    (re.compile(r"\b(?:AKIA|ASIA|AROA|AIDA)[A-Z0-9]{16}\b"), "[AWS_ACCESS_KEY]"),

    # AWS secret / generic long base64 secret patterns labelled with keyword
    (re.compile(
        r'(?i)(?:secret[_\-\s]?(?:key|access)?|api[_\-\s]?key|access[_\-\s]?token)'
        r'\s*[:=]\s*["\']?[A-Za-z0-9/+\-_]{20,}["\']?'
    ), "[SECRET_VALUE]"),

    # PEM private key header
    (re.compile(
        r"-----BEGIN (?:RSA |EC |DSA |OPENSSH )?PRIVATE KEY-----[\s\S]*?-----END [\w ]+ PRIVATE KEY-----",
        re.MULTILINE,
    ), "[PRIVATE_KEY]"),

    # Email
    (re.compile(
        r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}"
    ), "[EMAIL]"),

    # Indian PAN card (5 alpha + 4 digits + 1 alpha)
    (re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"), "[PAN_REDACTED]"),

    # Indian IFSC code
    (re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b"), "[IFSC_REDACTED]"),

    # Indian phone (10 digits, optional +91/0 prefix)
    (re.compile(
        r"(?<!\d)(?:\+91[\s\-]?|0)?[6-9]\d{9}(?!\d)"
    ), "[PHONE]"),

    # 12-digit Aadhaar / government ID
    (re.compile(r"\b\d{4}[\s\-]?\d{4}[\s\-]?\d{4}\b"), "[AADHAAR]"),

    # Credit / debit card (13-19 digits, optional dashes/spaces)
    (re.compile(
        r"\b(?:\d[ \-]?){13,18}\d\b"
    ), "[CARD_NUMBER]"),

    # US SSN: XXX-XX-XXXX
    (re.compile(r"\b\d{3}-\d{2}-\d{4}\b"), "[SSN]"),

    # Internal / RFC1918 / loopback IPs
    (re.compile(
        r"\b(?:127\.\d+\.\d+\.\d+|10\.\d+\.\d+\.\d+"
        r"|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+"
        r"|192\.168\.\d+\.\d+"
        r"|169\.254\.\d+\.\d+"
        r"|::1"
        r"|localhost)\b",
        re.IGNORECASE,
    ), "[INTERNAL_IP]"),

    # Bank account numbers (10–16 contiguous digits, not already a card)
    (re.compile(r"\b\d{10,16}\b"), "[ACCT_REDACTED]"),
]

# ---------------------------------------------------------------------------
# Result dataclass
# ---------------------------------------------------------------------------

@dataclass
class ScrubResult:
    """Return value from :meth:`PIIGuard.scrub`."""
    scrubbed_text: str
    entity_counts: dict[str, int] = field(default_factory=dict)
    total_masked: int = 0
    token_map_hash: str = ""  # SHA-256 of original→placeholder mapping for audit


# ---------------------------------------------------------------------------
# PIIGuard
# ---------------------------------------------------------------------------

class PIIGuard:
    """
    Zero-trust PII & secrets scrubber.

    Thread-safe singleton — use :func:`get_pii_guard` to obtain it.
    Presidio and spaCy are lazily loaded on first use; if unavailable the
    fast regex pass still runs and provides strong coverage.
    """

    def __init__(self) -> None:
        self._presidio_lock = threading.Lock()
        self._presidio_loaded = False
        self._analyzer: Any = None     # presidio_analyzer.AnalyzerEngine
        self._anonymizer: Any = None   # presidio_anonymizer.AnonymizerEngine

    # ------------------------------------------------------------------
    # Lazy Presidio loader
    # ------------------------------------------------------------------
    def _try_load_presidio(self) -> bool:
        """Attempt to lazy-load Presidio + spaCy.  Returns True on success."""
        if self._presidio_loaded:
            return self._analyzer is not None

        with self._presidio_lock:
            if self._presidio_loaded:
                return self._analyzer is not None
            try:
                from presidio_analyzer import AnalyzerEngine  # type: ignore[import]
                from presidio_anonymizer import AnonymizerEngine  # type: ignore[import]
                import spacy  # type: ignore[import]

                if not spacy.util.is_package("en_core_web_sm"):
                    raise ImportError("en_core_web_sm not installed")

                self._analyzer = AnalyzerEngine()
                self._anonymizer = AnonymizerEngine()
                self._presidio_loaded = True
                logger.info("Presidio NLP loaded (en_core_web_sm)")
                return True
            except Exception as exc:
                self._presidio_loaded = True  # don't retry
                logger.info("Presidio not available, using regex-only mode: %s", type(exc).__name__)
                return False

    # ------------------------------------------------------------------
    # Core scrub
    # ------------------------------------------------------------------
    def scrub(self, text: str, max_chars: int = 8_000) -> ScrubResult:
        """
        Scrub PII from *text*.

        Pass 1 — fast regex (always).
        Pass 2 — Presidio NLP (when available).

        Parameters
        ----------
        text:
            Raw inbound text (ticket, transcript, file content).
        max_chars:
            Truncate input before processing to bound latency.

        Returns
        -------
        ScrubResult
        """
        if not text:
            return ScrubResult(scrubbed_text="", total_masked=0, token_map_hash="")

        bounded = text[:max_chars]
        entity_counts: dict[str, int] = {}

        # --- Pass 1: fast regex -------------------------------------------
        working = bounded
        for pattern, placeholder in _FAST_PATTERNS:
            matches = pattern.findall(working)
            if matches:
                entity_counts[placeholder] = entity_counts.get(placeholder, 0) + len(matches)
                working = pattern.sub(placeholder, working)

        # --- Pass 2: Presidio NLP (optional) --------------------------------
        if self._try_load_presidio() and self._analyzer is not None:
            try:
                results = self._analyzer.analyze(text=working, language="en")
                if results:
                    from presidio_anonymizer.entities import OperatorConfig  # type: ignore[import]
                    anonymized = self._anonymizer.anonymize(
                        text=working,
                        analyzer_results=results,
                        operators={"DEFAULT": OperatorConfig("replace", {"new_value": "[PII]"})},
                    )
                    for r in results:
                        label = f"[{r.entity_type}]"
                        entity_counts[label] = entity_counts.get(label, 0) + 1
                    working = anonymized.text
            except Exception as exc:
                logger.warning("Presidio anonymization failed, keeping regex result: %s", exc)

        total = sum(entity_counts.values())

        # Build a lightweight audit hash (not reversible — just for dedup)
        token_map_hash = hashlib.sha256(
            (bounded + working).encode("utf-8", errors="replace")
        ).hexdigest()[:16]

        return ScrubResult(
            scrubbed_text=working,
            entity_counts=entity_counts,
            total_masked=total,
            token_map_hash=token_map_hash,
        )


# ---------------------------------------------------------------------------
# Module-level singleton
# ---------------------------------------------------------------------------
_guard: PIIGuard | None = None
_guard_lock = threading.Lock()


def get_pii_guard() -> PIIGuard:
    """Return the process-wide :class:`PIIGuard` singleton."""
    global _guard
    if _guard is None:
        with _guard_lock:
            if _guard is None:
                _guard = PIIGuard()
    return _guard
