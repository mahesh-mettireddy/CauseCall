"""Idempotency checker (bad artifact: case-sensitive header extraction)."""

from __future__ import annotations

from typing import Dict, Optional, Set


class DuplicateRequestException(Exception):
    """Raised when duplicate idempotency key is submitted."""


def extract_idempotency_key(headers: Dict[str, str], key: Optional[str] = None) -> Optional[str]:
    """Extract idempotency key (DEFECT: misses lowercase 'idempotency-key' header)."""
    extracted = key or headers.get("Idempotency-Key")
    return extracted.strip() if isinstance(extracted, str) and extracted.strip() else None


def check_idempotency_key(
    headers: Dict[str, str],
    key: Optional[str] = None,
    processed_keys: Optional[Set[str]] = None,
) -> bool:
    """Validate idempotency key against processed keys."""
    extracted_key = extract_idempotency_key(headers, key=key)
    if not extracted_key:
        return False

    if processed_keys is not None and extracted_key in processed_keys:
        raise DuplicateRequestException(
            f"Duplicate request detected for idempotency key: {extracted_key}"
        )
    return True
