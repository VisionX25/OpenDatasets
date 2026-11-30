#!/usr/bin/env python3
"""Bounded, SSRF-hardened live URL validation for changed dataset URLs (Phase 5)."""

from __future__ import annotations

import argparse
import ipaddress
import json
import socket
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_source_links import (  # noqa: E402
    RESTRICTED_HOSTNAMES,
    SSRFSecurityError,
    build_safe_opener,
    is_ip_restricted,
)
from scripts.monitor_source_links import HostRateLimiter  # noqa: E402

OUTCOME_REACHABLE = "reachable"
OUTCOME_REDIRECTED = "redirected"
OUTCOME_AUTH_REQUIRED = "authentication_required"
OUTCOME_ACCESS_RESTRICTED = "access_restricted"
OUTCOME_RATE_LIMITED = "rate_limited"
OUTCOME_TEMP_UNAVAILABLE = "temporarily_unavailable"
OUTCOME_CONFIRMED_MISSING = "confirmed_missing"
OUTCOME_INVALID_URL = "invalid_url"
OUTCOME_UNSAFE_URL = "unsafe_url"
OUTCOME_INCONCLUSIVE = "inconclusive"

DEFAULT_TIMEOUT = 8.0
DEFAULT_RETRIES = 1
DEFAULT_RETRY_DELAY = 0.25
DEFAULT_MAX_REDIRECTS = 5
DEFAULT_MAX_RESPONSE_BYTES = 65536
DEFAULT_CONCURRENCY = 4
DEFAULT_MAX_URLS = 50
DEFAULT_MAX_TOTAL_REQUESTS = 120
DEFAULT_MAX_RUNTIME_SECONDS = 60.0
DEFAULT_USER_AGENT = "OpenDatasets-PreMerge-Validator/1.0 (+https://github.com/VisionX25/OpenDatasets)"


class NetworkBudget:
    """Thread-safe global request and runtime budget tracker."""

    def __init__(
        self,
        max_requests: int = DEFAULT_MAX_TOTAL_REQUESTS,
        max_runtime_seconds: float = DEFAULT_MAX_RUNTIME_SECONDS,
    ) -> None:
        self.max_requests = max_requests
        self.max_runtime_seconds = max_runtime_seconds
        self._start = time.monotonic()
        self._lock = threading.Lock()
        self.requests_made = 0
        self.exhausted_reason: str | None = None

    def try_consume_request(self) -> tuple[bool, str]:
        with self._lock:
            elapsed = time.monotonic() - self._start
            if elapsed > self.max_runtime_seconds:
                self.exhausted_reason = f"Global runtime budget ({self.max_runtime_seconds}s) exceeded"
                return False, self.exhausted_reason
            if self.requests_made >= self.max_requests:
                self.exhausted_reason = f"Global request budget ({self.max_requests}) exhausted"
                return False, self.exhausted_reason
            self.requests_made += 1
            return True, ""

INTERNAL_SUFFIXES = (".localhost", ".local", ".internal", ".corp", ".lan", ".home", ".arpa")


def _check_ip_safe(ip_str: str) -> tuple[bool, str]:
    """Validate IPv4/IPv6 including IPv4-mapped IPv6 addresses."""
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False, f"Invalid IP format: {ip_str}"

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        mapped_restricted, reason = is_ip_restricted(str(ip.ipv4_mapped))
        if mapped_restricted:
            return False, f"IPv4-mapped restricted address: {reason}"

    restricted, reason = is_ip_restricted(ip_str)
    if restricted:
        return False, reason
    return True, ""


def validate_url_security(url: str) -> tuple[str, str]:
    """Validate URL syntax and SSRF safety before making any network request.

    Returns:
        ("ok", "") if safe, or (OUTCOME_INVALID_URL | OUTCOME_UNSAFE_URL, reason).
    """
    if not isinstance(url, str) or not url.strip():
        return OUTCOME_INVALID_URL, "Empty URL"

    raw = url.strip()
    if any(ch.isspace() for ch in raw):
        return OUTCOME_INVALID_URL, "URL contains whitespace"

    try:
        parsed = urllib.parse.urlparse(raw)
    except Exception as exc:
        return OUTCOME_INVALID_URL, f"Malformed URL: {exc}"

    scheme = (parsed.scheme or "").lower()
    if not scheme:
        return OUTCOME_INVALID_URL, "Missing URL scheme"
    if scheme not in ("http", "https"):
        return OUTCOME_UNSAFE_URL, f"Unsupported URL scheme '{scheme}'"

    if parsed.username is not None or parsed.password is not None:
        return OUTCOME_UNSAFE_URL, "URL contains embedded credentials"

    hostname = parsed.hostname
    if not hostname:
        return OUTCOME_INVALID_URL, "Missing hostname"

    host_clean = hostname.lower().strip(".")
    if host_clean in RESTRICTED_HOSTNAMES or any(host_clean.endswith(sfx) for sfx in INTERNAL_SUFFIXES):
        return OUTCOME_UNSAFE_URL, f"Restricted internal hostname '{host_clean}'"

    # Check IP literal
    try:
        ipaddress.ip_address(host_clean)
        ok, reason = _check_ip_safe(host_clean)
        if not ok:
            return OUTCOME_UNSAFE_URL, reason
        return "ok", ""
    except ValueError:
        pass

    # Reject single-label internal hostnames (e.g. "redis", "metadata", "intranet")
    if "." not in host_clean:
        return OUTCOME_UNSAFE_URL, f"Internal single-label hostname '{host_clean}' rejected"

    # Resolve DNS and verify all returned IPv4/IPv6 addresses
    port = parsed.port or (443 if scheme == "https" else 80)
    try:
        addr_infos = socket.getaddrinfo(host_clean, port, 0, socket.SOCK_STREAM)
    except socket.gaierror as exc:
        return OUTCOME_INCONCLUSIVE, f"DNS resolution failed for '{host_clean}': {exc}"
    except Exception as exc:
        return OUTCOME_INCONCLUSIVE, f"DNS lookup error for '{host_clean}': {exc}"

    if not addr_infos:
        return OUTCOME_INCONCLUSIVE, f"DNS returned no addresses for '{host_clean}'"

    for _, _, _, _, sockaddr in addr_infos:
        ip_str = sockaddr[0]
        ok, reason = _check_ip_safe(ip_str)
        if not ok:
            return OUTCOME_UNSAFE_URL, f"Hostname '{host_clean}' resolves to restricted IP ({reason})"

    return "ok", ""


def _classify_status(status_code: int, redirected: bool) -> str:
    if 200 <= status_code < 300:
        return OUTCOME_REDIRECTED if redirected else OUTCOME_REACHABLE
    if status_code == 401:
        return OUTCOME_AUTH_REQUIRED
    if status_code == 403:
        return OUTCOME_ACCESS_RESTRICTED
    if status_code in (404, 410):
        return OUTCOME_CONFIRMED_MISSING
    if status_code == 429:
        return OUTCOME_RATE_LIMITED
    if 500 <= status_code < 600:
        return OUTCOME_TEMP_UNAVAILABLE
    return OUTCOME_INCONCLUSIVE


def _perform_single_request(
    opener: urllib.request.OpenerDirector,
    url: str,
    method: str,
    timeout: float,
    max_response_bytes: int,
) -> tuple[int, str | None, int]:
    """Execute one HTTP request without auto-redirect, reading at most max_response_bytes."""
    headers = {"User-Agent": DEFAULT_USER_AGENT}
    if method == "GET":
        headers["Range"] = f"bytes=0-{min(1023, max_response_bytes - 1)}"
    req = urllib.request.Request(url, headers=headers, method=method)
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            location = resp.headers.get("Location") if resp.headers else None
            total_read = 0
            if method == "GET":
                chunk = resp.read(max_response_bytes + 1)
                total_read = len(chunk)
                if total_read > max_response_bytes:
                    raise ValueError(f"Response exceeded max_response_bytes ({max_response_bytes})")
            return int(status), location, total_read
    except urllib.error.HTTPError as err:
        location = err.headers.get("Location") if err.headers else None
        return int(err.code), location, 0


def validate_single_url(
    url: str,
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    opener: urllib.request.OpenerDirector | None = None,
    rate_limiter: HostRateLimiter | None = None,
    budget: NetworkBudget | None = None,
    retry_delay: float = DEFAULT_RETRY_DELAY,
) -> dict[str, Any]:
    """Validate a single URL with SSRF protection, bounded redirects, HEAD->GET fallback, and retries."""
    start = time.monotonic()
    sec_status, sec_reason = validate_url_security(url)
    if sec_status != "ok":
        return {
            "url": url,
            "outcome": sec_status,
            "status_code": None,
            "redirect_chain": [],
            "final_url": None,
            "method_used": None,
            "elapsed_ms": int((time.monotonic() - start) * 1000),
            "error": sec_reason,
        }

    safe_opener = opener or build_safe_opener()
    attempt = 0
    last_result: dict[str, Any] | None = None

    while attempt <= retries:
        if attempt > 0 and retry_delay > 0:
            time.sleep(retry_delay)
        attempt += 1
        current_url = url
        redirect_chain: list[str] = []
        redirected = False
        method_used = "HEAD"

        try:
            for hop in range(max_redirects + 1):
                if budget is not None:
                    ok_budget, budget_reason = budget.try_consume_request()
                    if not ok_budget:
                        return {
                            "url": url,
                            "outcome": OUTCOME_INCONCLUSIVE,
                            "status_code": None,
                            "redirect_chain": redirect_chain,
                            "final_url": current_url,
                            "method_used": method_used,
                            "elapsed_ms": int((time.monotonic() - start) * 1000),
                            "error": budget_reason,
                        }
                if rate_limiter is not None:
                    host = (urllib.parse.urlparse(current_url).hostname or "").lower()
                    rate_limiter.acquire(host)

                status, location, _ = _perform_single_request(
                    safe_opener, current_url, method_used, timeout, max_response_bytes
                )

                # Fallback from HEAD to bounded GET if server rejects HEAD
                if method_used == "HEAD" and status in (403, 405, 501):
                    if budget is not None:
                        ok_budget, budget_reason = budget.try_consume_request()
                        if not ok_budget:
                            return {
                                "url": url,
                                "outcome": OUTCOME_INCONCLUSIVE,
                                "status_code": status,
                                "redirect_chain": redirect_chain,
                                "final_url": current_url,
                                "method_used": method_used,
                                "elapsed_ms": int((time.monotonic() - start) * 1000),
                                "error": budget_reason,
                            }
                    method_used = "GET"
                    status, location, _ = _perform_single_request(
                        safe_opener, current_url, "GET", timeout, max_response_bytes
                    )

                if status in (301, 302, 303, 307, 308) and location:
                    if hop >= max_redirects:
                        return {
                            "url": url,
                            "outcome": OUTCOME_INCONCLUSIVE,
                            "status_code": status,
                            "redirect_chain": redirect_chain,
                            "final_url": current_url,
                            "method_used": method_used,
                            "elapsed_ms": int((time.monotonic() - start) * 1000),
                            "error": f"Exceeded max redirects ({max_redirects})",
                        }
                    next_url = urllib.parse.urljoin(current_url, location)
                    next_sec, next_reason = validate_url_security(next_url)
                    if next_sec != "ok":
                        return {
                            "url": url,
                            "outcome": OUTCOME_UNSAFE_URL if next_sec == OUTCOME_UNSAFE_URL else next_sec,
                            "status_code": status,
                            "redirect_chain": redirect_chain + [next_url],
                            "final_url": next_url,
                            "method_used": method_used,
                            "elapsed_ms": int((time.monotonic() - start) * 1000),
                            "error": f"Redirect target blocked: {next_reason}",
                        }
                    redirect_chain.append(next_url)
                    current_url = next_url
                    redirected = True
                    continue

                outcome = _classify_status(status, redirected)
                res = {
                    "url": url,
                    "outcome": outcome,
                    "status_code": status,
                    "redirect_chain": redirect_chain,
                    "final_url": current_url,
                    "method_used": method_used,
                    "elapsed_ms": int((time.monotonic() - start) * 1000),
                    "error": None if outcome in (OUTCOME_REACHABLE, OUTCOME_REDIRECTED) else f"HTTP {status}",
                }
                if outcome == OUTCOME_TEMP_UNAVAILABLE and attempt <= retries:
                    last_result = res
                    break
                return res

        except SSRFSecurityError as exc:
            return {
                "url": url,
                "outcome": OUTCOME_UNSAFE_URL,
                "status_code": None,
                "redirect_chain": redirect_chain,
                "final_url": current_url,
                "method_used": method_used,
                "elapsed_ms": int((time.monotonic() - start) * 1000),
                "error": f"SSRF blocked at connection time: {exc}",
            }
        except ValueError as exc:
            return {
                "url": url,
                "outcome": OUTCOME_INCONCLUSIVE,
                "status_code": None,
                "redirect_chain": redirect_chain,
                "final_url": current_url,
                "method_used": method_used,
                "elapsed_ms": int((time.monotonic() - start) * 1000),
                "error": str(exc),
            }
        except (TimeoutError, socket.timeout, urllib.error.URLError, OSError) as exc:
            last_result = {
                "url": url,
                "outcome": OUTCOME_TEMP_UNAVAILABLE,
                "status_code": None,
                "redirect_chain": redirect_chain,
                "final_url": current_url,
                "method_used": method_used,
                "elapsed_ms": int((time.monotonic() - start) * 1000),
                "error": str(exc),
            }
            if attempt <= retries:
                continue
            return last_result

    return last_result or {
        "url": url,
        "outcome": OUTCOME_INCONCLUSIVE,
        "status_code": None,
        "redirect_chain": [],
        "final_url": None,
        "method_used": None,
        "elapsed_ms": int((time.monotonic() - start) * 1000),
        "error": "Validation exhausted retries",
    }


def validate_changed_urls(
    url_entries: list[dict[str, str]],
    timeout: float = DEFAULT_TIMEOUT,
    retries: int = DEFAULT_RETRIES,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    max_response_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    concurrency: int = DEFAULT_CONCURRENCY,
    opener: urllib.request.OpenerDirector | None = None,
    max_urls: int = DEFAULT_MAX_URLS,
    max_total_requests: int = DEFAULT_MAX_TOTAL_REQUESTS,
    max_runtime_seconds: float = DEFAULT_MAX_RUNTIME_SECONDS,
) -> dict[str, Any]:
    """Deduplicate and validate changed dataset URLs with bounded concurrency and global budgets."""
    dedup: dict[str, dict[str, Any]] = {}
    for entry in url_entries:
        u = str(entry.get("url") or "").strip()
        if not u:
            continue
        if u not in dedup:
            dedup[u] = {"url": u, "dataset_ids": set(), "field_paths": set()}
        if entry.get("dataset_id"):
            dedup[u]["dataset_ids"].add(entry["dataset_id"])
        if entry.get("field_path"):
            dedup[u]["field_paths"].add(entry["field_path"])

    all_unique_urls = sorted(dedup.keys())
    if not all_unique_urls:
        return {"checked_count": 0, "deferred_count": 0, "requests_made": 0, "budget_exhausted": False, "results": [], "summary": {}}

    active_urls = all_unique_urls[:max_urls]
    deferred_urls = all_unique_urls[max_urls:]

    rate_limiter = HostRateLimiter(delay_seconds=0.25)
    safe_opener = opener or build_safe_opener()
    budget = NetworkBudget(max_requests=max_total_requests, max_runtime_seconds=max_runtime_seconds)
    workers = max(1, min(concurrency, len(active_urls)))
    url_results: dict[str, dict[str, Any]] = {}

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {
            executor.submit(
                validate_single_url,
                u,
                timeout,
                retries,
                max_redirects,
                max_response_bytes,
                safe_opener,
                rate_limiter,
                budget,
            ): u
            for u in active_urls
        }
        for fut in as_completed(futures):
            u = futures[fut]
            try:
                res = fut.result()
            except Exception as exc:
                res = {
                    "url": u,
                    "outcome": OUTCOME_INCONCLUSIVE,
                    "status_code": None,
                    "redirect_chain": [],
                    "final_url": None,
                    "method_used": None,
                    "elapsed_ms": 0,
                    "error": f"Unexpected validator error: {exc}",
                }
            res["dataset_ids"] = sorted(dedup[u]["dataset_ids"])
            res["field_paths"] = sorted(dedup[u]["field_paths"])
            url_results[u] = res

    for u in deferred_urls:
        url_results[u] = {
            "url": u,
            "outcome": OUTCOME_INCONCLUSIVE,
            "status_code": None,
            "redirect_chain": [],
            "final_url": None,
            "method_used": None,
            "elapsed_ms": 0,
            "error": f"URL deferred: exceeded max_urls budget ({max_urls})",
            "dataset_ids": sorted(dedup[u]["dataset_ids"]),
            "field_paths": sorted(dedup[u]["field_paths"]),
        }

    ordered = [url_results[u] for u in all_unique_urls]
    summary: dict[str, int] = {}
    for item in ordered:
        o = item["outcome"]
        summary[o] = summary.get(o, 0) + 1

    deferred_count = len(deferred_urls) + sum(
        1 for u in active_urls if "budget" in str(url_results[u].get("error") or "").lower()
    )

    return {
        "checked_count": len(ordered),
        "deferred_count": deferred_count,
        "requests_made": budget.requests_made,
        "budget_exhausted": bool(deferred_urls or budget.exhausted_reason),
        "summary": summary,
        "results": ordered,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Validate changed dataset URLs safely")
    parser.add_argument("urls", nargs="*", help="URLs to validate")
    args = parser.parse_args(argv)
    entries = [{"url": u, "dataset_id": "cli", "field_path": "cli"} for u in args.urls]
    report = validate_changed_urls(entries)
    print(json.dumps(report, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
