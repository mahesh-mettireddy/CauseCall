"""
Tests for engine/ingest.py

Covers:
- Allowed/blocked extensions and MIME types
- File size limit (2 MB)
- PII scrubbing on ingested content
- JSON, CSV, Markdown, plain-text parsing
- PDF parsing (skipped if pypdf unavailable)
"""

from __future__ import annotations

import json
import pytest
from engine.ingest import ingest_file, MAX_FILE_BYTES, ALLOWED_EXTENSIONS


# ---------------------------------------------------------------------------
# Plain-text
# ---------------------------------------------------------------------------
def test_txt_ingest_basic() -> None:
    content = b"Hello world. Contact alice@example.com for details."
    r = ingest_file("notes.txt", content, "text/plain")
    assert r.error is None
    assert "alice@example.com" not in r.scrubbed_content
    assert r.pii_masked_count >= 1
    assert r.format == "txt"
    assert r.char_count > 0


def test_md_ingest() -> None:
    md = b"# Incident Report\n\nCall 9876543210 for escalation."
    r = ingest_file("report.md", md, "text/markdown")
    assert r.error is None
    assert "9876543210" not in r.scrubbed_content


def test_log_ingest() -> None:
    log = b"2024-01-01 ERROR: DB host 192.168.1.5 unreachable\n"
    r = ingest_file("app.log", log, "text/plain")
    assert r.error is None
    assert "192.168.1.5" not in r.scrubbed_content


# ---------------------------------------------------------------------------
# JSON
# ---------------------------------------------------------------------------
def test_json_ingest() -> None:
    payload = json.dumps({"email": "foo@bar.com", "amount": 100}).encode()
    r = ingest_file("data.json", payload, "application/json")
    assert r.error is None
    assert "foo@bar.com" not in r.scrubbed_content
    assert r.pii_masked_count >= 1


def test_malformed_json_still_scrubbed() -> None:
    payload = b'{"email": "bad@test.com", missing_quote: 1'
    r = ingest_file("bad.json", payload)
    assert r.error is None
    assert "bad@test.com" not in r.scrubbed_content


# ---------------------------------------------------------------------------
# CSV
# ---------------------------------------------------------------------------
def test_csv_ingest() -> None:
    csv_data = b"name,email,phone\nAlice,alice@test.com,9876543210\n"
    r = ingest_file("users.csv", csv_data, "text/csv")
    assert r.error is None
    assert "alice@test.com" not in r.scrubbed_content
    assert "9876543210" not in r.scrubbed_content
    assert r.pii_masked_count >= 2


# ---------------------------------------------------------------------------
# Size limit
# ---------------------------------------------------------------------------
def test_size_limit_enforced() -> None:
    oversized = b"x" * (MAX_FILE_BYTES + 1)
    r = ingest_file("big.txt", oversized)
    assert r.error is not None
    assert "2 MB" in r.error


# ---------------------------------------------------------------------------
# Extension allowlist
# ---------------------------------------------------------------------------
def test_disallowed_extension_blocked() -> None:
    r = ingest_file("malware.exe", b"MZ\x90\x00")
    assert r.error is not None
    assert ".exe" in r.error or "not allowed" in r.error.lower()


def test_py_extension_accepted_as_inert_text() -> None:
    r = ingest_file("script.py", b"def check_cutoff(hour: int):\n    return hour < 16\n")
    assert r.error is None
    assert r.format == "py"
    assert "check_cutoff" in r.scrubbed_content


def test_xml_xxe_rejected() -> None:
    xxe = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><foo>&xxe;</foo>'
    r = ingest_file("payload.xml", xxe)
    assert r.error is not None
    assert "doctype" in r.error.lower() or "entity" in r.error.lower()


def test_all_allowed_extensions_accepted() -> None:
    for ext in ALLOWED_EXTENSIONS:
        r = ingest_file(f"test{ext}", b"safe content only", "text/plain")
        # PDF may fail without pypdf; others should succeed
        if ext == ".pdf":
            continue
        assert r.error is None, f"Unexpected error for {ext}: {r.error}"


# ---------------------------------------------------------------------------
# PDF (conditional)
# ---------------------------------------------------------------------------
def test_pdf_ingest_skipped_without_pypdf() -> None:
    """Either succeeds with pypdf or returns a parse error — never crashes."""
    # Minimal valid PDF stub
    pdf_stub = b"%PDF-1.4\n1 0 obj\n<< /Type /Catalog >>\nendobj\n%%EOF"
    r = ingest_file("doc.pdf", pdf_stub, "application/pdf")
    # No crash is the invariant; error is acceptable for malformed stub
    assert isinstance(r.error, (str, type(None)))


# ---------------------------------------------------------------------------
# Preview
# ---------------------------------------------------------------------------
def test_preview_length() -> None:
    content = b"A" * 1000
    r = ingest_file("long.txt", content)
    assert len(r.preview) <= 400
