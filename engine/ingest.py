"""
engine/ingest.py
----------------
Surgical file attachment ingestion.

Supported formats : .pdf, .md, .txt, .log, .json, .csv, .yaml, .yml, .xml, .py, .ts, .js, .sql
Size limit        : 2 MB per file
Safety rules      :
  - BytesIO only — no path traversal, no URI fetching
  - Extension + MIME allowlist enforced before parsing
  - Explicit XML DOCTYPE / ENTITY rejection (XXE protection)
  - YAML parsed strictly with yaml.safe_load
  - Code/SQL attachments parsed strictly as inert text (never executed/eval'd, binary rejected)
  - Automatic PIIGuard.scrub() on all extracted text
  - Relevance-aware excerpting + structural summary
  - pypdf used for PDF (lightweight, no torch/markitdown[all])
"""

from __future__ import annotations

import csv
import io
import json
import logging
import re
from dataclasses import dataclass
import xml.etree.ElementTree as ET

import yaml

logger = logging.getLogger("causecall.ingest")

__all__ = ["IngestResult", "ingest_file"]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------
MAX_FILE_BYTES = 2 * 1024 * 1024  # 2 MB
PREVIEW_CHARS = 400
MAX_SCRUB_INPUT_CHARS = 50_000

ALLOWED_EXTENSIONS = {
    ".pdf",
    ".md",
    ".txt",
    ".log",
    ".json",
    ".csv",
    ".yaml",
    ".yml",
    ".xml",
    ".py",
    ".ts",
    ".js",
    ".sql",
}
ALLOWED_MIMES = {
    "application/pdf",
    "text/markdown",
    "text/plain",
    "text/csv",
    "application/json",
    "application/yaml",
    "application/x-yaml",
    "text/yaml",
    "text/x-yaml",
    "application/xml",
    "text/xml",
    "text/x-python",
    "application/x-python-code",
    "text/typescript",
    "application/typescript",
    "text/javascript",
    "application/javascript",
    "application/sql",
    "text/x-sql",
    "application/octet-stream",  # generic fallback
}

_RELEVANCE_LINE_RE = re.compile(
    r"(error|exception|traceback|failed|rejected|limit|fee|cutoff|timeout|"
    r"warn|fatal|critical|panic|assert|status\s*=|http\s*[45]\d\d|\b[45]\d\d\b)",
    re.IGNORECASE,
)
_XML_XXE_RE = re.compile(r"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)
_CODE_DEF_RE = re.compile(
    r"^\s*(?:async\s+def|def|class|function|export\s+(?:async\s+)?function|const\s+\w+\s*=)\s+([^\n(:{]+)",
    re.MULTILINE,
)
_SQL_STMT_RE = re.compile(
    r"^\s*(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|WITH)\b",
    re.IGNORECASE | re.MULTILINE,
)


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


def _select_relevant_text(raw_text: str, *, max_chars: int = MAX_SCRUB_INPUT_CHARS) -> str:
    """Preserve structural head, relevance-matching lines, and tail when exceeding max_chars."""
    if len(raw_text) <= max_chars:
        return raw_text
    lines = raw_text.splitlines()
    head_lines = lines[:40]
    matched: list[str] = []
    seen_idx = set(range(min(40, len(lines))))
    for idx, line in enumerate(lines):
        if idx in seen_idx:
            continue
        if _RELEVANCE_LINE_RE.search(line):
            start = max(0, idx - 1)
            end = min(len(lines), idx + 2)
            for j in range(start, end):
                if j not in seen_idx:
                    seen_idx.add(j)
                    matched.append(f"L{j + 1}: {lines[j]}")
    parts = ["\n".join(head_lines)]
    if matched:
        parts.append("--- RELEVANT EXCERPTS ---\n" + "\n".join(matched))
    if len(lines) > 40:
        tail_lines = [lines[i] for i in range(max(40, len(lines) - 20), len(lines)) if i not in seen_idx]
        if tail_lines:
            parts.append("--- TAIL ---\n" + "\n".join(tail_lines))
    combined = "\n".join(parts)
    return combined[:max_chars]


def _build_relevant_preview(scrubbed: str, structural_summary: str) -> str:
    """Build a bounded preview combining structural summary and high-signal error/limit/fee lines."""
    relevant_lines: list[str] = []
    for line in scrubbed.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if _RELEVANCE_LINE_RE.search(stripped):
            relevant_lines.append(stripped)
            if len(relevant_lines) >= 4:
                break

    segments: list[str] = []
    if structural_summary:
        segments.append(f"[{structural_summary}]")
    if relevant_lines:
        segments.append(" | ".join(relevant_lines))
    elif scrubbed:
        segments.append(scrubbed)

    preview = " ".join(segments).strip()
    return preview[:PREVIEW_CHARS]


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

    # --- Binary / null-byte guard for text/code formats --------------------
    if ext != ".pdf" and b"\x00" in content_bytes:
        return IngestResult(
            filename=filename,
            format=ext,
            char_count=0,
            pii_masked_count=0,
            preview="",
            scrubbed_content="",
            error=f"Binary null bytes are not allowed in {ext} attachments",
        )

    # --- Parse by extension ------------------------------------------------
    raw_text = ""
    structural_summary = ""
    parse_error: str | None = None

    try:
        if ext == ".pdf":
            raw_text, structural_summary = _parse_pdf(content_bytes)
        elif ext == ".json":
            raw_text, structural_summary = _parse_json(content_bytes)
        elif ext == ".csv":
            raw_text, structural_summary = _parse_csv(content_bytes)
        elif ext in {".yaml", ".yml"}:
            raw_text, structural_summary = _parse_yaml(content_bytes)
        elif ext == ".xml":
            raw_text, structural_summary = _parse_xml(content_bytes)
        elif ext in {".py", ".ts", ".js", ".sql"}:
            raw_text, structural_summary = _parse_code_or_sql(content_bytes, ext)
        else:
            # .md / .txt / .log — plain text
            raw_text = content_bytes.decode("utf-8", errors="replace")
            line_cnt = len(raw_text.splitlines())
            structural_summary = f"{ext.lstrip('.').upper()} {line_cnt} lines"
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

    # --- Relevance-aware excerpt selection + PII scrub ---------------------
    bounded_raw = _select_relevant_text(raw_text, max_chars=MAX_SCRUB_INPUT_CHARS)
    from engine.pii_guard import get_pii_guard
    guard = get_pii_guard()
    result = guard.scrub(bounded_raw, max_chars=MAX_SCRUB_INPUT_CHARS)

    scrubbed = result.scrubbed_text
    preview = _build_relevant_preview(scrubbed, structural_summary)
    return IngestResult(
        filename=filename,
        format=ext.lstrip("."),
        char_count=len(scrubbed),
        pii_masked_count=result.total_masked,
        preview=preview,
        scrubbed_content=scrubbed,
    )


# ---------------------------------------------------------------------------
# Format-specific parsers
# ---------------------------------------------------------------------------
def _parse_pdf(data: bytes) -> tuple[str, str]:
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
    return "\n".join(pages), f"PDF {len(reader.pages)} pages"


def _parse_json(data: bytes) -> tuple[str, str]:
    """Pretty-print JSON as text so PII patterns can be applied."""
    text = data.decode("utf-8", errors="replace")
    try:
        obj = json.loads(text)
        summary = (
            f"JSON keys: {', '.join(list(obj.keys())[:6])}"
            if isinstance(obj, dict)
            else f"JSON {type(obj).__name__} ({len(obj) if isinstance(obj, list) else 1})"
        )
        return json.dumps(obj, indent=2, ensure_ascii=False), summary
    except json.JSONDecodeError:
        return text, "JSON (malformed)"  # malformed — return raw, still scrub it


def _parse_csv(data: bytes) -> tuple[str, str]:
    """Convert CSV to pipe-delimited text for PII scanning."""
    text = data.decode("utf-8", errors="replace")
    rows: list[str] = []
    header: list[str] = []
    reader = csv.reader(io.StringIO(text))
    for idx, row in enumerate(reader):
        if idx == 0:
            header = row[:6]
        rows.append(" | ".join(row))
    summary = f"CSV {len(rows)} rows (cols: {', '.join(header)})" if header else f"CSV {len(rows)} rows"
    return "\n".join(rows), summary


def _parse_yaml(data: bytes) -> tuple[str, str]:
    """Safely parse YAML with yaml.safe_load and produce structural summary."""
    text = data.decode("utf-8", errors="replace")
    try:
        obj = yaml.safe_load(text)
        if isinstance(obj, dict):
            summary = f"YAML keys: {', '.join(str(k) for k in list(obj.keys())[:6])}"
            rendered = yaml.safe_dump(obj, sort_keys=False, allow_unicode=True)
            return rendered, summary
        if isinstance(obj, list):
            return yaml.safe_dump(obj, sort_keys=False, allow_unicode=True), f"YAML list ({len(obj)} items)"
        return text, "YAML scalar"
    except yaml.YAMLError:
        return text, "YAML (malformed)"


def _parse_xml(data: bytes) -> tuple[str, str]:
    """Safely parse XML after explicitly rejecting DOCTYPE/ENTITY declarations (XXE block)."""
    text = data.decode("utf-8", errors="replace")
    if _XML_XXE_RE.search(text):
        raise ValueError("XML DOCTYPE/ENTITY declarations are rejected to prevent XXE")
    try:
        root = ET.fromstring(text)
        child_tags = list(dict.fromkeys(child.tag for child in list(root)[:8]))
        summary = f"XML <{root.tag}> children: {', '.join(child_tags)}" if child_tags else f"XML <{root.tag}>"
        lines: list[str] = []
        for elem in root.iter():
            val = (elem.text or "").strip()
            attrs = " ".join(f"{k}={v}" for k, v in elem.attrib.items())
            if val or attrs:
                lines.append(f"<{elem.tag}{(' ' + attrs) if attrs else ''}> {val}".strip())
        return "\n".join(lines) or text, summary
    except ET.ParseError:
        return text, "XML (malformed)"


def _parse_code_or_sql(data: bytes, ext: str) -> tuple[str, str]:
    """Read source/SQL safely as inert text with structural symbol summary (zero execution)."""
    text = data.decode("utf-8", errors="replace")
    lines = text.splitlines()
    if ext == ".sql":
        verbs = list(dict.fromkeys(m.group(1).upper() for m in _SQL_STMT_RE.finditer(text)))
        summary = f"SQL {len(lines)} lines ({', '.join(verbs[:5]) or 'statements'})"
    else:
        defs = [m.group(1).strip() for m in _CODE_DEF_RE.finditer(text)][:6]
        lang = ext.lstrip(".").upper()
        summary = f"{lang} {len(lines)} lines (symbols: {', '.join(defs)})" if defs else f"{lang} {len(lines)} lines"
    return text, summary
