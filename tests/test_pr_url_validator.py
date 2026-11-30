"""Regression tests for scripts/pr_url_validator.py (SSRF, redirects, retries, classification)."""

from __future__ import annotations

import socket
import urllib.error
from io import BytesIO
from unittest.mock import patch

from scripts.pr_url_validator import (
    OUTCOME_ACCESS_RESTRICTED,
    OUTCOME_AUTH_REQUIRED,
    OUTCOME_CONFIRMED_MISSING,
    OUTCOME_INCONCLUSIVE,
    OUTCOME_INVALID_URL,
    OUTCOME_RATE_LIMITED,
    OUTCOME_REACHABLE,
    OUTCOME_REDIRECTED,
    OUTCOME_TEMP_UNAVAILABLE,
    OUTCOME_UNSAFE_URL,
    validate_changed_urls,
    validate_single_url,
    validate_url_security,
)


class _FakeResp:
    def __init__(self, status: int, body: bytes = b"ok", headers: dict | None = None):
        self.status = status
        self._buf = BytesIO(body)
        self.headers = headers or {}

    def getcode(self) -> int:
        return self.status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args) -> None:
        return None


class _FakeOpener:
    def __init__(self, handler):
        self.handler = handler
        self.calls: list[tuple[str, str]] = []

    def open(self, req, timeout=8.0):
        self.calls.append((req.get_method(), req.full_url))
        res = self.handler(req)
        if isinstance(res, Exception):
            raise res
        return res


def _mock_public_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def test_ssrf_blocks_unsafe_destinations() -> None:
    unsafe_urls = [
        "http://127.0.0.1/data",
        "http://10.0.0.1/secret",
        "http://172.16.0.1/internal",
        "http://192.168.1.1/router",
        "http://169.254.169.254/latest/meta-data/",
        "http://[::1]/loopback",
        "http://[::ffff:127.0.0.1]/mapped",
        "http://[fe80::1]/link-local",
        "http://[fc00::1]/ula",
        "http://localhost/admin",
        "http://metadata.google.internal/computeMetadata/v1/",
        "http://internal-service/api",
        "https://user:pass@example.com/private",
        "ftp://example.com/file.tar.gz",
        "file:///etc/passwd",
    ]
    for u in unsafe_urls:
        status, _ = validate_url_security(u)
        assert status == OUTCOME_UNSAFE_URL, f"Expected unsafe_url for {u}, got {status}"


def test_invalid_url_syntax() -> None:
    for u in ["", "not a url", "https://exa mple.com"]:
        status, _ = validate_url_security(u)
        assert status == OUTCOME_INVALID_URL


def test_dns_resolving_to_private_ipv4_and_ipv6_blocked() -> None:
    with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.1.2.3", 443))]):
        status, _ = validate_url_security("https://evil-rebind.example.com/data")
        assert status == OUTCOME_UNSAFE_URL

    with patch("socket.getaddrinfo", return_value=[(socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:192.168.0.1", 443, 0, 0))]):
        status, _ = validate_url_security("https://evil-v6.example.com/data")
        assert status == OUTCOME_UNSAFE_URL


def test_reachable_and_head_rejected_get_fallback() -> None:
    opener = _FakeOpener(
        lambda req: _FakeResp(405) if req.get_method() == "HEAD" else _FakeResp(206, b"partial")
    )
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        res = validate_single_url("https://example.org/dataset", opener=opener, retries=0)
    assert res["outcome"] == OUTCOME_REACHABLE
    assert res["method_used"] == "GET"
    assert opener.calls == [("HEAD", "https://example.org/dataset"), ("GET", "https://example.org/dataset")]


def test_redirect_and_redirect_ssrf_blocked() -> None:
    # Valid redirect
    opener_ok = _FakeOpener(
        lambda req: _FakeResp(302, headers={"Location": "https://cdn.example.org/ds"})
        if req.full_url == "https://example.org/ds"
        else _FakeResp(200)
    )
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        res_ok = validate_single_url("https://example.org/ds", opener=opener_ok, retries=0)
    assert res_ok["outcome"] == OUTCOME_REDIRECTED
    assert res_ok["final_url"] == "https://cdn.example.org/ds"

    # SSRF via redirect to cloud metadata
    opener_ssrf = _FakeOpener(
        lambda req: _FakeResp(302, headers={"Location": "http://169.254.169.254/latest/meta-data/"})
    )
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        res_ssrf = validate_single_url("https://example.org/ds", opener=opener_ssrf, retries=0)
    assert res_ssrf["outcome"] == OUTCOME_UNSAFE_URL


def test_http_status_classifications_and_oversized() -> None:
    cases = [
        (401, OUTCOME_AUTH_REQUIRED),
        (403, OUTCOME_ACCESS_RESTRICTED),
        (404, OUTCOME_CONFIRMED_MISSING),
        (429, OUTCOME_RATE_LIMITED),
        (503, OUTCOME_TEMP_UNAVAILABLE),
    ]
    for code, expected in cases:
        opener = _FakeOpener(lambda req, c=code: urllib.error.HTTPError(req.full_url, c, "err", {}, None))
        with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
            res = validate_single_url("https://example.org/item", opener=opener, retries=0)
        assert res["outcome"] == expected

    # Timeout
    opener_to = _FakeOpener(lambda req: TimeoutError("timed out"))
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        res_to = validate_single_url("https://example.org/slow", opener=opener_to, retries=0)
    assert res_to["outcome"] == OUTCOME_TEMP_UNAVAILABLE

    # Oversized GET response
    opener_big = _FakeOpener(
        lambda req: _FakeResp(405) if req.get_method() == "HEAD" else _FakeResp(200, b"x" * 200)
    )
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        res_big = validate_single_url(
            "https://example.org/huge", opener=opener_big, retries=0, max_response_bytes=100
        )
    assert res_big["outcome"] == OUTCOME_INCONCLUSIVE


def test_url_deduplication() -> None:
    opener = _FakeOpener(lambda req: _FakeResp(200))
    entries = [
        {"dataset_id": "ds-1", "field_path": "homepage_url", "url": "https://example.org/shared"},
        {"dataset_id": "ds-2", "field_path": "source_references[0].url", "url": "https://example.org/shared"},
    ]
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        report = validate_changed_urls(entries, opener=opener)
    assert report["checked_count"] == 1
    assert report["results"][0]["dataset_ids"] == ["ds-1", "ds-2"]
    assert len(opener.calls) == 1


def test_socket_level_dns_rebinding_http_and_https_blocked() -> None:
    from scripts.audit_source_links import SSRFSecurityError, create_safe_connection

    # Simulate DNS rebinding: pre-check saw public IP, but at socket connect time DNS returns 127.0.0.1
    with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))]):
        try:
            create_safe_connection(("rebind.example.com", 443), timeout=2.0)
            assert False, "Expected SSRFSecurityError"
        except SSRFSecurityError:
            pass

    # Verify build_safe_opener blocks proxy env bypass and auto-redirects for both HTTP and HTTPS
    from scripts.audit_source_links import build_safe_opener

    opener = build_safe_opener()
    handler_names = {type(h).__name__ for h in opener.handlers}
    assert "NoRedirectHandler" in handler_names
    assert not any(getattr(h, "proxies", None) for h in opener.handlers)
    assert "SafeHTTPHandler" in handler_names
    assert "SafeHTTPSHandler" in handler_names


def test_global_url_network_budget_exhaustion() -> None:
    opener = _FakeOpener(lambda req: _FakeResp(200))
    entries = [
        {"dataset_id": f"ds-{i}", "field_path": "homepage_url", "url": f"https://example.org/{i}"}
        for i in range(5)
    ]
    with patch("socket.getaddrinfo", side_effect=_mock_public_dns):
        report = validate_changed_urls(entries, opener=opener, max_urls=3, max_total_requests=2)
    assert report["checked_count"] == 5
    assert report["budget_exhausted"] is True
    assert report["deferred_count"] >= 2
    assert report["summary"].get(OUTCOME_INCONCLUSIVE, 0) >= 2
    assert report["requests_made"] <= 2
