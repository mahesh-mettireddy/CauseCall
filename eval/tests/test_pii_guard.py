"""
Tests for engine/pii_guard.py

Covers:
- Fast regex: email, phone, API keys, JWT, AWS keys, SSN, internal IPs
- Canary PII types that MUST be masked before any LLM call
- PIIGuard.scrub() idempotency
- ScrubResult fields
"""

from __future__ import annotations

import pytest
from engine.pii_guard import PIIGuard, ScrubResult, get_pii_guard


@pytest.fixture
def guard() -> PIIGuard:
    return PIIGuard()


# ---------------------------------------------------------------------------
# Email
# ---------------------------------------------------------------------------
def test_email_masked(guard: PIIGuard) -> None:
    r = guard.scrub("Contact me at alice@example.com for details.")
    assert "alice@example.com" not in r.scrubbed_text
    assert "[EMAIL]" in r.scrubbed_text
    assert r.total_masked >= 1


# ---------------------------------------------------------------------------
# Phone
# ---------------------------------------------------------------------------
def test_indian_phone_masked(guard: PIIGuard) -> None:
    r = guard.scrub("Call me on +91 9876543210 anytime.")
    assert "9876543210" not in r.scrubbed_text
    assert r.total_masked >= 1


# ---------------------------------------------------------------------------
# API key patterns
# ---------------------------------------------------------------------------
def test_sk_api_key_masked(guard: PIIGuard) -> None:
    r = guard.scrub("Use key sk-abcdefghijklmnopqrstuvwxyz1234567890 for auth.")
    assert "sk-abcdefghijklmnopqrstuvwxyz1234567890" not in r.scrubbed_text
    assert r.total_masked >= 1


def test_github_pat_masked(guard: PIIGuard) -> None:
    r = guard.scrub("token: ghp_ABCDEFGHIJKLMNOPQRSTUVWXYZabcdef1234")
    assert "ghp_" not in r.scrubbed_text
    assert r.total_masked >= 1


# ---------------------------------------------------------------------------
# AWS access key
# ---------------------------------------------------------------------------
def test_aws_key_masked(guard: PIIGuard) -> None:
    r = guard.scrub("AWS_ACCESS_KEY_ID=AKIAIOSFODNN7EXAMPLE")
    assert "AKIAIOSFODNN7EXAMPLE" not in r.scrubbed_text
    assert r.total_masked >= 1


# ---------------------------------------------------------------------------
# JWT
# ---------------------------------------------------------------------------
def test_jwt_masked(guard: PIIGuard) -> None:
    jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJ1c2VyMSJ9.SflKxwRJSMeKKF2QT4fwpMeJf36POk6yJV_adQssw5c"
    r = guard.scrub(f"Authorization: Bearer {jwt}")
    assert "eyJhbGciOiJIUzI1NiJ9" not in r.scrubbed_text
    assert r.total_masked >= 1


# ---------------------------------------------------------------------------
# SSN
# ---------------------------------------------------------------------------
def test_ssn_masked(guard: PIIGuard) -> None:
    r = guard.scrub("SSN is 123-45-6789 for this claim.")
    assert "123-45-6789" not in r.scrubbed_text
    assert r.total_masked >= 1


# ---------------------------------------------------------------------------
# Internal IPs
# ---------------------------------------------------------------------------
def test_internal_ip_masked(guard: PIIGuard) -> None:
    r = guard.scrub("DB host is 192.168.1.100 and backup is 10.0.0.5")
    assert "192.168.1.100" not in r.scrubbed_text
    assert "10.0.0.5" not in r.scrubbed_text
    assert r.total_masked >= 2


def test_loopback_masked(guard: PIIGuard) -> None:
    r = guard.scrub("Service running on 127.0.0.1:5432")
    assert "127.0.0.1" not in r.scrubbed_text


def test_metadata_ip_masked(guard: PIIGuard) -> None:
    r = guard.scrub("Fetching http://169.254.169.254/latest/meta-data/")
    assert "169.254.169.254" not in r.scrubbed_text


# ---------------------------------------------------------------------------
# Private key
# ---------------------------------------------------------------------------
def test_private_key_masked(guard: PIIGuard) -> None:
    text = "-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQ...\n-----END RSA PRIVATE KEY-----"
    r = guard.scrub(text)
    assert "MIIE" not in r.scrubbed_text
    assert "[PRIVATE_KEY]" in r.scrubbed_text


# ---------------------------------------------------------------------------
# ScrubResult fields
# ---------------------------------------------------------------------------
def test_scrub_result_fields(guard: PIIGuard) -> None:
    r = guard.scrub("Send to foo@bar.com and call 9876543210")
    assert isinstance(r, ScrubResult)
    assert isinstance(r.entity_counts, dict)
    assert r.total_masked >= 2
    assert len(r.token_map_hash) == 16  # SHA256 prefix


# ---------------------------------------------------------------------------
# Idempotency
# ---------------------------------------------------------------------------
def test_idempotent(guard: PIIGuard) -> None:
    text = "My email is test@example.com"
    once = guard.scrub(text).scrubbed_text
    twice = guard.scrub(once).scrubbed_text
    assert once == twice


# ---------------------------------------------------------------------------
# Empty / clean input
# ---------------------------------------------------------------------------
def test_empty_input(guard: PIIGuard) -> None:
    r = guard.scrub("")
    assert r.scrubbed_text == ""
    assert r.total_masked == 0


def test_clean_text_unchanged(guard: PIIGuard) -> None:
    text = "Transfer completed successfully for the customer."
    r = guard.scrub(text)
    assert r.scrubbed_text == text
    assert r.total_masked == 0


# ---------------------------------------------------------------------------
# Singleton
# ---------------------------------------------------------------------------
def test_singleton() -> None:
    a = get_pii_guard()
    b = get_pii_guard()
    assert a is b
