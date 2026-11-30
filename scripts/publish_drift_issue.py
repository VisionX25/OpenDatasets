#!/usr/bin/env python3
"""Rolling GitHub issue publisher for metadata drift detection (Phase 5).

Maintains a single rolling issue identified by a stable HTML marker, tracking
newly detected drift, previously unresolved findings, confirmed resolved findings,
temporarily inconclusive checks, and batch coverage statistics without unbounded
body growth.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any, Callable

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.detect_metadata_drift import (  # noqa: E402
    DRIFT_CONFIRMED_CHANGE,
    DRIFT_INCONCLUSIVE,
    DRIFT_NEW_REVISION,
    DRIFT_NO_CHANGE,
    DRIFT_RATE_LIMITED,
    DRIFT_TEMP_UNAVAILABLE,
    validate_drift_artifacts,
)
from scripts.publish_pr_comment import (  # noqa: E402
    EXPECTED_BOT_LOGIN,
    _default_github_api,
    escape_untrusted_text,
)

DRIFT_ISSUE_MARKER = "<!-- opendatasets-metadata-drift-rolling-issue -->"
DRIFT_ISSUE_TITLE = "Automated Metadata Drift Monitor (Rolling Report)"
MAX_ITEMS_PER_SECTION = 25
MAX_ISSUE_CHARS = 60000


def _sanitize_text(val: Any) -> str:
    """Escape mentions, HTML, and Markdown injection from external provider metadata."""
    return escape_untrusted_text(val, max_len=240).replace(DRIFT_ISSUE_MARKER, "")


def build_rolling_issue_body(
    report: dict[str, Any],
    state: dict[str, Any],
) -> str:
    """Build bounded, deterministic rolling issue body from drift report and persistent state."""
    scan_ts = report.get("scan_timestamp") or state.get("last_run_at") or "unknown"
    total_targets = report.get("total_provider_targets", 0)
    batch_checked = report.get("batch_checked", 0)
    cursor_start = report.get("cursor_start", 0)
    cursor_next = report.get("cursor_next", 0)

    current_results = report.get("results", [])
    current_keys = {
        f"{r.get('dataset_id')}::{r.get('provider')}::{r.get('provider_id')}": r
        for r in current_results
    }

    newly_detected: list[str] = []
    confirmed_resolved: list[str] = []
    temp_inconclusive: list[str] = []
    unresolved_historical: list[str] = []

    for k, r in sorted(current_keys.items()):
        outcome = r.get("outcome")
        label = f"`{r.get('dataset_id')}` ({r.get('provider')}:{_sanitize_text(r.get('provider_id'))})"
        if outcome in (DRIFT_CONFIRMED_CHANGE, DRIFT_NEW_REVISION):
            changes_str = _sanitize_text("; ".join(r.get("changes", [])))
            newly_detected.append(f"- {label} — **{outcome}**: {changes_str}")
        elif outcome in (DRIFT_TEMP_UNAVAILABLE, DRIFT_RATE_LIMITED, DRIFT_INCONCLUSIVE):
            temp_inconclusive.append(f"- {label} — `{outcome}`: {_sanitize_text(r.get('error'))}")
        elif outcome == DRIFT_NO_CHANGE:
            # If it was previously in state with confirmed_change, note resolved
            prev = state.get("records", {}).get(k, {})
            if prev.get("last_outcome") == DRIFT_CONFIRMED_CHANGE:
                confirmed_resolved.append(f"- {label} — verified consistent in latest scan")

    for k, rec in sorted((state.get("records") or {}).items()):
        if k in current_keys:
            continue
        if rec.get("last_outcome") in (DRIFT_CONFIRMED_CHANGE, DRIFT_NEW_REVISION):
            label = f"`{rec.get('dataset_id')}` ({rec.get('provider')}:{_sanitize_text(rec.get('provider_id'))})"
            changes_str = _sanitize_text("; ".join(rec.get("changes", [])))
            unresolved_historical.append(f"- {label} (last checked {rec.get('last_checked_at')}): {changes_str}")

    coverage_count = len(state.get("records") or {})
    coverage_pct = (coverage_count / total_targets * 100.0) if total_targets else 0.0

    lines: list[str] = [
        DRIFT_ISSUE_MARKER,
        "# OpenDatasets Automated Metadata Drift Monitor",
        "",
        "This rolling issue tracks upstream metadata changes detected across Hugging Face and Zenodo providers.",
        "Authoritative dataset files are **never** modified automatically; all findings require curator review.",
        "",
        f"- **Last Successful Scan:** `{scan_ts}`",
        f"- **Latest Batch:** `{batch_checked}` targets checked (cursor `{cursor_start}` -> `{cursor_next}`)",
        f"- **Catalog Provider Coverage:** `{coverage_count} / {total_targets}` targets tracked ({coverage_pct:.1f}%)",
        "",
    ]

    def _append_section(title: str, items: list[str], empty_msg: str) -> None:
        lines.append(f"## {title} ({len(items)})")
        if not items:
            lines.append(f"_{empty_msg}_")
        else:
            for item in items[:MAX_ITEMS_PER_SECTION]:
                lines.append(item)
            if len(items) > MAX_ITEMS_PER_SECTION:
                lines.append(f"- ... and {len(items) - MAX_ITEMS_PER_SECTION} more item(s) in workflow artifact.")
        lines.append("")

    _append_section("Newly Detected Drift (Latest Batch)", newly_detected, "No new drift detected in latest batch.")
    _append_section("Previously Unresolved Findings", unresolved_historical, "No previously unresolved findings.")
    _append_section("Confirmed Resolved Findings", confirmed_resolved, "No resolved findings in latest batch.")
    _append_section("Temporarily Inconclusive Checks", temp_inconclusive, "No inconclusive checks in latest batch.")

    body = "\n".join(lines).strip() + "\n"
    if len(body) > MAX_ISSUE_CHARS:
        body = body[: MAX_ISSUE_CHARS - 64] + "\n\n... (truncated to respect GitHub issue body limit)\n"
    return body


def publish_rolling_drift_issue(
    repo: str,
    report: dict[str, Any],
    state: dict[str, Any],
    token: str,
    expected_bot_login: str = EXPECTED_BOT_LOGIN,
    api_fn: Callable[[str, str, str, dict[str, Any] | None], tuple[int, Any]] = _default_github_api,
) -> dict[str, Any]:
    """Discover existing bot-owned rolling drift issue by marker (paginated) and update it."""
    api_base = f"https://api.github.com/repos/{repo}"
    body = build_rolling_issue_body(report, state)

    existing_issue_number: int | None = None
    for page in range(1, 21):
        status, issues = api_fn("GET", f"{api_base}/issues?state=open&per_page=100&page={page}", token, None)
        if status != 200 or not isinstance(issues, list):
            raise RuntimeError(f"Failed to list open issues in {repo} (HTTP {status}).")

        for iss in issues:
            if isinstance(iss, dict) and "pull_request" not in iss:
                if DRIFT_ISSUE_MARKER in str(iss.get("body") or ""):
                    user_login = str((iss.get("user") or {}).get("login") or "")
                    if user_login == expected_bot_login:
                        existing_issue_number = int(iss["number"])
                        break
        if existing_issue_number is not None or len(issues) < 100:
            break

    if existing_issue_number is not None:
        u_status, _ = api_fn(
            "PATCH",
            f"{api_base}/issues/{existing_issue_number}",
            token,
            {"title": DRIFT_ISSUE_TITLE, "body": body},
        )
        if u_status not in (200, 201):
            raise RuntimeError(f"Failed to update rolling drift issue #{existing_issue_number} (HTTP {u_status}).")
        return {"action": "updated", "issue_number": existing_issue_number}

    c_status, created = api_fn(
        "POST",
        f"{api_base}/issues",
        token,
        {"title": DRIFT_ISSUE_TITLE, "body": body},
    )
    if c_status not in (200, 201):
        raise RuntimeError(f"Failed to create rolling drift issue (HTTP {c_status}).")
    return {
        "action": "created",
        "issue_number": created.get("number") if isinstance(created, dict) else None,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Publish metadata drift report to rolling GitHub issue")
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--report-json", type=Path, required=True)
    parser.add_argument("--state-json", type=Path, required=True)
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        print("[ERROR] GITHUB_TOKEN is required to update rolling drift issue.", file=sys.stderr)
        return 1

    state, report = validate_drift_artifacts(args.state_json, args.report_json)
    res = publish_rolling_drift_issue(repo=args.repo, report=report, state=state, token=token)
    print(f"[DRIFT ISSUE] {json.dumps(res)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
