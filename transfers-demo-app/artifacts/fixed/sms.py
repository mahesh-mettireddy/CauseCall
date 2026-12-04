"""SMS dispatcher (fixed artifact: 3-attempt retry policy per DOC-SMS-01)."""

from __future__ import annotations

import logging
import time
from typing import Any, Callable, Optional

logger = logging.getLogger("notifications.sms")


class SMSDeliveryException(Exception):
    """Raised when downstream SMS gateway rejects delivery after all retries."""


def _default_gateway(recipient: str, message: str) -> bool:
    return True


def send_sms_notification(
    recipient: str,
    message: str,
    trace_id: Optional[str] = None,
    gateway_fn: Optional[Callable[[str, str], bool]] = None,
    max_attempts: int = 3,
    backoff_seconds: float = 0.0,
) -> dict[str, Any]:
    """Dispatch SMS notification with up to 3 retry attempts."""
    trace_prefix = f"[{trace_id}] " if trace_id else ""
    call_fn = gateway_fn or _default_gateway
    attempts = 0
    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        logger.info("%sSMS dispatch attempt %d/%d to [PHONE_REDACTED]", trace_prefix, attempt, max_attempts)
        if bool(call_fn(recipient, message)):
            logger.info("%sSMS delivered successfully on attempt %d", trace_prefix, attempt)
            return {"delivered": True, "attempts": attempts}
        if attempt < max_attempts and backoff_seconds > 0:
            time.sleep(backoff_seconds * (2 ** (attempt - 1)))

    logger.error("%sFailed SMS delivery after %d attempts", trace_prefix, attempts)
    raise SMSDeliveryException(f"Failed to deliver SMS after {attempts} attempts")
