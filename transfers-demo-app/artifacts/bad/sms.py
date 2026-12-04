"""SMS dispatcher (bad artifact: single dispatch attempt with no retry)."""

from __future__ import annotations

import logging
from typing import Any, Callable, Optional

logger = logging.getLogger("notifications.sms")


class SMSDeliveryException(Exception):
    """Raised when downstream SMS gateway rejects delivery."""


def _default_gateway(recipient: str, message: str) -> bool:
    return True


def send_sms_notification(
    recipient: str,
    message: str,
    trace_id: Optional[str] = None,
    gateway_fn: Optional[Callable[[str, str], bool]] = None,
) -> dict[str, Any]:
    """Dispatch SMS notification without retries (DEFECT: fails on transient 503)."""
    trace_prefix = f"[{trace_id}] " if trace_id else ""
    logger.info("%sInitiating SMS dispatch to [PHONE_REDACTED]", trace_prefix)

    call_fn = gateway_fn or _default_gateway
    delivered = bool(call_fn(recipient, message))
    if not delivered:
        logger.error("%sFailed delivery on attempt 1 — SMS gateway unavailable", trace_prefix)
        raise SMSDeliveryException("Failed to deliver SMS to [PHONE_REDACTED]")

    logger.info("%sSMS delivered successfully on attempt 1", trace_prefix)
    return {"delivered": True, "attempts": 1}
