"""
engine/ingest.py
----------------
Surgical file attachment ingestion.

Supported formats : .pdf, .md, .txt, .log, .json, .csv
Size limit        : 2 MB per file
Safety rules      :
  - BytesIO only — no path traversal, no URI fetching
  - Extension + MIME allowlist enforced before parsing
  - Automatic PIIGuard.scrub() on all extracted text
  - pypdf used for PDF (lightweight, no torch/markitdown[all])
"""

from __future__ import annotations

import csv
import io
import json
import logging
from dataclasses import dataclass

logger = logging.getLogger("triagepilot.ingest")

__all__ = ["IngestResult", "ingest_file"]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB
PREVIEW_CHARS = 400

ALLOWED_EXTENSIONS = {".pdf", ".md", ".txt", ".log", ".json", ".csv"}
ALLOWED_MIMES = {
    "application/pdf",
    "text/markdown",
    "text/plain",
    "text/csv",
    "application/json",
    "application/octet-stream",  # generic fallback
}


# ---------------------------------------------------------------------------
# Result
# ---------------------------------------------------------------------------
@dataclass
class IngestResult:
    filename: str
    format: str
    char_count: int
    pii_masked_count: int
    preview: str
    scrubbed_content: str
    error: str | None = None


# ---------------------------------------------------------------------------
# Core ingestion
# ---------------------------------------------------------------------------
def ingest_file(
    filename: str,
    content_bytes: bytes,
    mime_type: str = "application/octet-stream",
) -> IngestResult:
    """
    Parse *content_bytes* as *filename* and return a scrubbed :class:`IngestResult`.

    Parameters
    ----------
    filename    : Original filename (used for extension detection).
    content_bytes: Raw file bytes (already in memory — no disk I/O).
    mime_type   : Declared MIME type from the upload request.
    """
    import os

    name_lower = filename.lower().strip()
    ext = os.path.splitext(name_lower)[1]

    # --- Size guard --------------------------------------------------------
    if len(content_bytes) > MAX_FILE_BYTES:
        return IngestResult(
            filename=filename,
            format=ext or "unknown",
            char_count=0,
            pii_masked_count=0,
            preview="",
            scrubbed_content="",
            error=f"File exceeds 2 MB limit ({len(content_bytes):,} bytes)",
        )

    # --- Extension allowlist -----------------------------------------------
    if ext not in ALLOWED_EXTENSIONS:
        return IngestResult(
            filename=filename,
            format=ext or "unknown",
            char_count=0,
            pii_masked_count=0,
            preview="",
            scrubbed_content="",
            error=f"Extension '{ext}' not allowed. Supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    # --- MIME allowlist (soft check — log only, don't block) ---------------
    mime_base = mime_type.split(";")[0].strip().lower()
    if mime_base not in ALLOWED_MIMES:
        logger.warning("ingest_file: unexpected MIME %r for %r — proceeding by extension", mime_type, filename)

    # --- Parse by extension ------------------------------------------------
    raw_text = ""
    parse_error: str | None = None

    try:
        if ext == ".pdf":
            raw_text = _parse_pdf(content_bytes)
        elif ext == ".json":
            raw_text = _parse_json(content_bytes)
        elif ext == ".csv":
            raw_text = _parse_csv(content_bytes)
        else:
            # .md / .txt / .log — plain text
            raw_text = content_bytes.decode("utf-8", errors="replace")
    except Exception as exc:
        parse_error = f"Parse error: {exc}"
        logger.warning("ingest_file: failed to parse %r (%s): %s", filename, ext, exc)

    if parse_error:
        return IngestResult(
            filename=filename,
            format=ext,
            char_count=0,
            pii_masked_count=0,
            preview="",
            scrubbed_content="",
            error=parse_error,
        )

    # --- PII scrub ----------------------------------------------------------
    from engine.pii_guard import get_pii_guard
    guard = get_pii_guard()
    result = guard.scrub(raw_text, max_chars=50_000)

    scrubbed = result.scrubbed_text
    return IngestResult(
        filename=filename,
        format=ext.lstrip("."),
        char_count=len(scrubbed),
        pii_masked_count=result.total_masked,
        preview=scrubbed[:PREVIEW_CHARS],
        scrubbed_content=scrubbed,
    )


# ---------------------------------------------------------------------------
# Format-specific parsers
# ---------------------------------------------------------------------------
def _parse_pdf(data: bytes) -> str:
    """Extract text from a PDF using pypdf (lightweight, no torch)."""
    try:
        import pypdf  # type: ignore[import]
    except ImportError:
        raise ImportError("pypdf is required for PDF ingestion: pip install pypdf")

    reader = pypdf.PdfReader(io.BytesIO(data))
    pages: list[str] = []
    for page in reader.pages:
        try:
            pages.append(page.extract_text() or "")
        except Exception:
            pass
    return "\n".join(pages)


def _parse_json(data: bytes) -> str:
    """Pretty-print JSON as text so PII patterns can be applied."""
    text = data.decode("utf-8", errors="replace")
    try:
        obj = json.loads(text)
        return json.dumps(obj, indent=2, ensure_ascii=False)
    except json.JSONDecodeError:
        return text  # malformed — return raw, still scrub it


def _parse_csv(data: bytes) -> str:
    """Convert CSV to whitespace-separated text for PII scanning."""
    text = data.decode("utf-8", errors="replace")
    rows: list[str] = []
    reader = csv.reader(io.StringIO(text))
    for row in reader:
        rows.append(" | ".join(row))
    return "\n".join(rows)
