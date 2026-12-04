"""
api/ingest.py
-------------
POST /api/ingest/upload — file attachment ingestion endpoint.

Accepts multipart/form-data with a single ``file`` field.
Enforces 2 MB size limit, extension/MIME allowlist, and auto-scrubs PII.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, File, HTTPException, Request, UploadFile
from pydantic import BaseModel

from api.ratelimit import limiter
from engine.ingest import ALLOWED_EXTENSIONS, ingest_file

logger = logging.getLogger("triagepilot.api.ingest")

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

    Supported types: .pdf, .md, .txt, .log, .json, .csv (max 2 MB).
    Returns scrubbed content with PII masked — raw content never stored.
    """
    filename = (file.filename or "upload.txt").strip()
    content = await file.read()

    if len(content) > _MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=413,
            detail=f"File exceeds 2 MB limit ({len(content):,} bytes). "
                   f"Supported: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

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
