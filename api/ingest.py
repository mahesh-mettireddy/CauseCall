"""
api/ingest.py
-------------
POST /api/ingest/upload — file attachment ingestion endpoint.

Accepts multipart/form-data with a single ``file`` field.
Enforces 2 MB size limit, extension/MIME allowlist, and auto-scrubs PII.
"""

from __future__ import annotations

import logging
import os

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from api.ratelimit import limiter
from causecall.auth import authenticate_request
from causecall.store import get_state_store
from engine.ingest import ALLOWED_EXTENSIONS, ingest_file

logger = logging.getLogger("causecall.api.ingest")

router = APIRouter(prefix="/api/ingest", tags=["ingest"])

_MAX_UPLOAD_BYTES = 2 * 1024 * 1024  # 2 MB


class IngestResponse(BaseModel):
    filename: str
    format: str
    char_count: int
    pii_masked_count: int
    preview: str
    scrubbed_content: str
    error: str | None = None


@router.post("/upload", response_model=IngestResponse)
@limiter.limit("20/minute")
async def upload_attachment(
    request: Request,
    file: UploadFile = File(...),
) -> IngestResponse:
    """
    Parse and PII-scrub an uploaded file attachment.

    Supported types: .pdf, .md, .txt, .log, .json, .csv, .yaml, .yml, .xml, .py, .ts, .js, .sql (max 2 MB).
    Returns scrubbed content with PII masked — raw content never stored.
    """
    if os.getenv("CAUSECALL_MODE", "local").strip().lower() != "local":
        store = getattr(request.app.state, "causecall_store", None) or get_state_store()
        authenticate_request(request, store, require_csrf=True, require_reviewer=True)

    filename = (file.filename or "upload.txt").strip()
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total += len(chunk)
        if total > _MAX_UPLOAD_BYTES:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds 2 MB limit (>{_MAX_UPLOAD_BYTES:,} bytes). "
                       f"Supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
            )
        chunks.append(chunk)
    content = b"".join(chunks)

    mime = file.content_type or "application/octet-stream"
    result = ingest_file(filename, content, mime_type=mime)

    if result.error:
        raise HTTPException(status_code=422, detail=result.error)

    return IngestResponse(
        filename=result.filename,
        format=result.format,
        char_count=result.char_count,
        pii_masked_count=result.pii_masked_count,
        preview=result.preview,
        scrubbed_content=result.scrubbed_content,
    )
