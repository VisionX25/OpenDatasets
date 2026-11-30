#!/usr/bin/env python3
"""Authoritative DOI verification for added or modified dataset citations (Phase 5)."""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_source_links import build_safe_opener  # noqa: E402
from scripts.pr_url_validator import (  # noqa: E402
    DEFAULT_USER_AGENT,
    NetworkBudget,
    validate_url_security,
)
from scripts.validation_helpers import normalize_doi, normalize_title  # noqa: E402

DOI_VALID = "valid_doi"
DOI_INVALID_SYNTAX = "invalid_doi_syntax"
DOI_NOT_FOUND = "doi_not_found"
DOI_METADATA_MISMATCH = "metadata_mismatch"
DOI_CROSSREF_UNAVAILABLE = "crossref_unavailable"
DOI_DATACITE_ONLY = "datacite_only_doi"
DOI_RATE_LIMITED = "rate_limited"
DOI_INCONCLUSIVE = "inconclusive"

DOI_SYNTAX_RE = re.compile(r"^10\.\d{4,9}/[-._;()/:A-Za-z0-9]+$")
DEFAULT_TIMEOUT = 8.0
DEFAULT_MAX_BYTES = 262144
DEFAULT_MAX_DOIS = 25
DEFAULT_MAX_DOI_REQUESTS = 75
DEFAULT_MAX_DOI_RUNTIME = 45.0


def is_valid_doi_syntax(doi: str) -> bool:
    """Validate normalized DOI syntax against Crossref/IDF prefix rules."""
    norm = normalize_doi(doi)
    return bool(norm and DOI_SYNTAX_RE.match(norm))


def _fetch_json_safe(
    url: str,
    opener: urllib.request.OpenerDirector,
    timeout: float = DEFAULT_TIMEOUT,
    budget: NetworkBudget | None = None,
) -> tuple[int | None, dict[str, Any] | None, str | None]:
    """Perform a bounded, SSRF-safe GET request expecting JSON."""
    if budget is not None:
        ok_budget, budget_reason = budget.try_consume_request()
        if not ok_budget:
            return None, None, budget_reason

    sec_status, sec_reason = validate_url_security(url)
    if sec_status != "ok":
        return None, None, f"Security check blocked {url}: {sec_reason}"

    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": DEFAULT_USER_AGENT,
            "Accept": "application/json",
        },
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read(DEFAULT_MAX_BYTES + 1)
            if len(raw) > DEFAULT_MAX_BYTES:
                return int(status), None, "API response exceeded maximum size"
            try:
                data = json.loads(raw.decode("utf-8", errors="replace"))
            except json.JSONDecodeError as exc:
                return int(status), None, f"Malformed JSON from DOI API: {exc}"
            if not isinstance(data, dict):
                return int(status), None, "Unexpected non-object JSON from DOI API"
            return int(status), data, None
    except urllib.error.HTTPError as err:
        return int(err.code), None, f"HTTP {err.code}"
    except Exception as exc:
        return None, None, str(exc)


def _extract_crossref_meta(payload: dict[str, Any]) -> dict[str, Any]:
    msg = payload.get("message") if isinstance(payload.get("message"), dict) else {}
    titles = msg.get("title") or []
    title = titles[0] if isinstance(titles, list) and titles else None
    authors = []
    for a in msg.get("author") or []:
        if isinstance(a, dict):
            full = " ".join(p for p in [a.get("given", ""), a.get("family", "")] if p).strip()
            if full:
                authors.append(full)
    year = None
    for date_key in ("published-print", "published-online", "issued", "created"):
        part = msg.get(date_key, {})
        if isinstance(part, dict):
            dp = part.get("date-parts")
            if isinstance(dp, list) and dp and isinstance(dp[0], list) and dp[0]:
                year = dp[0][0]
                break
    return {
        "source": "crossref",
        "title": title,
        "authors": authors[:10],
        "year": year,
        "publisher": msg.get("publisher"),
        "resource_type": msg.get("type"),
    }


def _extract_datacite_meta(payload: dict[str, Any]) -> dict[str, Any]:
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    attrs = data.get("attributes") if isinstance(data.get("attributes"), dict) else {}
    titles = attrs.get("titles") or []
    title = None
    if isinstance(titles, list) and titles and isinstance(titles[0], dict):
        title = titles[0].get("title")
    creators = []
    for c in attrs.get("creators") or []:
        if isinstance(c, dict) and c.get("name"):
            creators.append(str(c["name"]))
    types = attrs.get("types") if isinstance(attrs.get("types"), dict) else {}
    return {
        "source": "datacite",
        "title": title,
        "authors": creators[:10],
        "year": attrs.get("publicationYear"),
        "publisher": attrs.get("publisher"),
        "resource_type": types.get("resourceTypeGeneral") or types.get("resourceType"),
    }


def _titles_compatible(expected_title: str, remote_title: str) -> bool:
    """Compare titles leniently without naive exact equality."""
    norm_exp = normalize_title(expected_title)
    norm_rem = normalize_title(remote_title)
    if not norm_exp or not norm_rem:
        return True
    if norm_exp in norm_rem or norm_rem in norm_exp:
        return True
    tok_exp = set(norm_exp.split())
    tok_rem = set(norm_rem.split())
    if tok_exp and tok_rem:
        overlap = len(tok_exp & tok_rem) / min(len(tok_exp), len(tok_rem))
        if overlap >= 0.25:
            return True
    ratio = difflib.SequenceMatcher(None, norm_exp, norm_rem).ratio()
    return ratio >= 0.40


def verify_single_doi(
    doi_entry: dict[str, Any],
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    budget: NetworkBudget | None = None,
) -> dict[str, Any]:
    """Verify a single DOI via Handle API, Crossref, and DataCite."""
    raw_doi = str(doi_entry.get("new_doi") or doi_entry.get("doi") or "").strip()
    norm_doi = normalize_doi(raw_doi)
    dataset_id = str(doi_entry.get("dataset_id") or "")
    dataset_name = str(doi_entry.get("dataset_name") or "")
    citation = doi_entry.get("citation") if isinstance(doi_entry.get("citation"), dict) else {}
    paper_title = citation.get("paper_title") if isinstance(citation.get("paper_title"), str) else ""

    base_result: dict[str, Any] = {
        "dataset_id": dataset_id,
        "raw_doi": raw_doi,
        "normalized_doi": norm_doi,
        "outcome": DOI_INCONCLUSIVE,
        "handle_resolved": False,
        "external_metadata": None,
        "notes": [],
    }

    if not is_valid_doi_syntax(raw_doi):
        base_result["outcome"] = DOI_INVALID_SYNTAX
        base_result["notes"].append(f"DOI '{raw_doi}' does not match valid 10.xxxx/... syntax.")
        return base_result

    safe_opener = opener or build_safe_opener()
    encoded_doi = urllib.parse.quote(norm_doi, safe="/")

    # 1. Check doi.org Handle API
    handle_url = f"https://doi.org/api/handles/{encoded_doi}"
    h_status, h_json, h_err = _fetch_json_safe(handle_url, safe_opener, timeout, budget=budget)
    handle_exists = False
    if h_status == 200 and h_json and h_json.get("responseCode") == 1:
        handle_exists = True
        base_result["handle_resolved"] = True
    elif h_status == 429:
        base_result["outcome"] = DOI_RATE_LIMITED
        base_result["notes"].append("doi.org Handle API returned HTTP 429 rate limit.")
        return base_result
    elif h_err and "budget" in h_err.lower():
        base_result["outcome"] = DOI_INCONCLUSIVE
        base_result["notes"].append(h_err)
        return base_result

    # 2. Query Crossref Works API
    cr_url = f"https://api.crossref.org/works/{encoded_doi}"
    cr_status, cr_json, cr_err = _fetch_json_safe(cr_url, safe_opener, timeout, budget=budget)
    if cr_status == 429:
        base_result["outcome"] = DOI_RATE_LIMITED
        base_result["notes"].append("Crossref API returned HTTP 429 rate limit.")
        return base_result

    remote_meta: dict[str, Any] | None = None
    crossref_unavailable = False

    if cr_status == 200 and cr_json:
        remote_meta = _extract_crossref_meta(cr_json)
    elif cr_status in (500, 502, 503, 504) or cr_status is None:
        crossref_unavailable = True
        base_result["notes"].append(f"Crossref unavailable: {cr_err or cr_status}")
    elif cr_status == 200 and cr_json is None and cr_err:
        crossref_unavailable = True
        base_result["notes"].append(cr_err)

    # 3. Query DataCite API if not found in Crossref (or Crossref unavailable)
    datacite_used = False
    if remote_meta is None:
        dc_url = f"https://api.datacite.org/dois/{encoded_doi}"
        dc_status, dc_json, dc_err = _fetch_json_safe(dc_url, safe_opener, timeout, budget=budget)
        if dc_status == 429:
            base_result["outcome"] = DOI_RATE_LIMITED
            base_result["notes"].append("DataCite API returned HTTP 429 rate limit.")
            return base_result
        if dc_status == 200 and dc_json:
            remote_meta = _extract_datacite_meta(dc_json)
            datacite_used = True
        elif cr_status == 404 and dc_status == 404 and not handle_exists:
            base_result["outcome"] = DOI_NOT_FOUND
            base_result["notes"].append("DOI not found in Handle API, Crossref, or DataCite.")
            return base_result
        elif crossref_unavailable and dc_status != 200:
            base_result["outcome"] = DOI_CROSSREF_UNAVAILABLE if not handle_exists else DOI_INCONCLUSIVE
            if dc_err:
                base_result["notes"].append(f"DataCite check note: {dc_err}")
            return base_result

    if remote_meta is None:
        base_result["outcome"] = DOI_INCONCLUSIVE if (handle_exists or crossref_unavailable) else DOI_NOT_FOUND
        if not handle_exists and not crossref_unavailable:
            base_result["notes"].append("DOI could not be resolved in Handle API or metadata registries.")
        return base_result

    base_result["external_metadata"] = remote_meta

    # 4. Metadata comparison (only flag mismatch when paper_title is explicitly present and clearly incompatible)
    remote_title = remote_meta.get("title") or ""
    if paper_title and remote_title:
        if not _titles_compatible(paper_title, remote_title):
            # Also check against dataset_name before flagging mismatch
            if not (dataset_name and _titles_compatible(dataset_name, remote_title)):
                base_result["outcome"] = DOI_METADATA_MISMATCH
                base_result["notes"].append(
                    f"Declared paper_title '{paper_title}' has low similarity to registry title '{remote_title}'."
                )
                return base_result

    base_result["outcome"] = DOI_DATACITE_ONLY if datacite_used else DOI_VALID
    if datacite_used:
        base_result["notes"].append("DOI resolved via DataCite registry (not indexed in Crossref).")
    return base_result


def verify_changed_dois(
    doi_entries: list[dict[str, Any]],
    opener: urllib.request.OpenerDirector | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    max_dois: int = DEFAULT_MAX_DOIS,
    max_total_requests: int = DEFAULT_MAX_DOI_REQUESTS,
    max_runtime_seconds: float = DEFAULT_MAX_DOI_RUNTIME,
) -> dict[str, Any]:
    """Verify added or modified DOIs within explicit global request and runtime budgets."""
    if not doi_entries:
        return {"checked_count": 0, "deferred_count": 0, "requests_made": 0, "budget_exhausted": False, "summary": {}, "results": []}

    budget = NetworkBudget(max_requests=max_total_requests, max_runtime_seconds=max_runtime_seconds)
    active = doi_entries[:max_dois]
    deferred = doi_entries[max_dois:]

    results = [verify_single_doi(entry, opener=opener, timeout=timeout, budget=budget) for entry in active]
    for entry in deferred:
        raw_doi = str(entry.get("new_doi") or entry.get("doi") or "").strip()
        results.append(
            {
                "dataset_id": str(entry.get("dataset_id") or ""),
                "raw_doi": raw_doi,
                "normalized_doi": normalize_doi(raw_doi),
                "outcome": DOI_INCONCLUSIVE,
                "handle_resolved": False,
                "external_metadata": None,
                "notes": [f"DOI deferred: exceeded max_dois budget ({max_dois})."],
            }
        )

    summary: dict[str, int] = {}
    for item in results:
        o = item["outcome"]
        summary[o] = summary.get(o, 0) + 1

    deferred_count = len(deferred) + sum(
        1 for item in results[: len(active)] if any("budget" in n.lower() for n in item.get("notes", []))
    )

    return {
        "checked_count": len(results),
        "deferred_count": deferred_count,
        "requests_made": budget.requests_made,
        "budget_exhausted": bool(deferred or budget.exhausted_reason),
        "summary": summary,
        "results": results,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify dataset citation DOIs")
    parser.add_argument("dois", nargs="*", help="DOI strings to verify")
    args = parser.parse_args(argv)
    entries = [{"dataset_id": "cli", "new_doi": d} for d in args.dois]
    print(json.dumps(verify_changed_dois(entries), indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
