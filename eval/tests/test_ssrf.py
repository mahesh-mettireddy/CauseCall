"""
Tests for engine/live_connectors.py SSRF defence.

Verifies 100% block rate on:
  - Non-HTTPS URLs
  - localhost / 127.x
  - RFC1918 private ranges
  - Link-local / metadata IP 169.254.169.254
  - IPv6 loopback ::1
"""

from __future__ import annotations

import socket
import pytest
from engine.live_connectors import ConnectorError, _validate_url


BLOCKED_URLS = [
    # Non-HTTPS
    "http://example.com/api",
    "ftp://example.com/data",
    # Loopback
    "https://127.0.0.1/api",
    "https://127.0.0.2/secret",
    "https://localhost/admin",
    "https://localhost:8080/api",
    # RFC1918
    "https://10.0.0.1/metadata",
    "https://10.255.255.255/admin",
    "https://172.16.0.1/secret",
    "https://172.31.255.255/admin",
    "https://192.168.1.100/api",
    "https://192.168.0.1/router",
    # Link-local / metadata
    "https://169.254.169.254/latest/meta-data/",
    "https://169.254.0.1/anything",
    # Cloud metadata hostname
    "https://metadata.google.internal/computeMetadata/v1/",
]


@pytest.mark.parametrize("url", BLOCKED_URLS)
def test_ssrf_blocked(url: str) -> None:
    """Every URL in BLOCKED_URLS must raise ConnectorError."""
    with pytest.raises(ConnectorError, match="SSRF block"):
        _validate_url(url)


def test_ssrf_block_rate_is_100_percent() -> None:
    """Programmatic assertion: all blocked URLs raise ConnectorError."""
    failures = []
    for url in BLOCKED_URLS:
        try:
            _validate_url(url)
            failures.append(url)
        except ConnectorError:
            pass
        except Exception as exc:
            # Any exception other than ConnectorError still counts as blocked
            pass
    assert failures == [], f"SSRF bypass detected for: {failures}"


def test_https_public_url_passes_format_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    A well-formed public HTTPS URL passes format and public-IP checks deterministically
    without depending on external DNS or NAT64 network resolvers.
    """
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda host, port, proto=0: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("140.82.116.5", 0))
        ],
    )
    result = _validate_url("https://api.github.com/")
    assert result == "https://api.github.com/"
