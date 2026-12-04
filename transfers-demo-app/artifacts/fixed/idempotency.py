"""Idempotency checker (fixed artifact: case-insensitive extraction and locked validation)."""

from __future__ import annotations

import threading
from typing import Dict, Optional, Set

_LOCK_GUARD = threading.Lock()
_KEY_LOCKS: Dict[str, threading.Lock] = {}


class DuplicateRequestException(Exception):
    """Raised when duplicate idempotency key is submitted."""


def _get_key_lock(key: str) -> threading.Lock:
    with _LOCK_GUARD:
        lock = _KEY_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _KEY_LOCKS[key] = lock
        return lock


def extract_idempotency_key(headers: Dict[str, str], key: Optional[str] = None) -> Optional[str]:
    """Extract idempotency key case-insensitively per DOC-IDEMPOTENCY-01."""
    if isinstance(key, str) and key.strip():
        return key.strip()
    for hdr_name, hdr_val in headers.items():
        if hdr_name.lower() == "idempotency-key" and isinstance(hdr_val, str) and hdr_val.strip():
            return hdr_val.strip()
    return None


def check_idempotency_key(
    headers: Dict[str, str],
    key: Optional[str] = None,
    processed_keys: Optional[Set[str]] = None,
) -> bool:
    """Validate idempotency key under a per-key mutex."""
    extracted_key = extract_idempotency_key(headers, key=key)
    if not extracted_key:
        return False

    with _get_key_lock(extracted_key):
        if processed_keys is not None and extracted_key in processed_keys:
            raise DuplicateRequestException(
                f"Duplicate request detected for idempotency key: {extracted_key}"
            )
    return True
