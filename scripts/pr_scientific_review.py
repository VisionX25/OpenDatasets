#!/usr/bin/env python3
"""Scientific pre-merge audit orchestrator and report generator (Phase 5).

Combines immutable change detection, field-level scientific diff, schema/ratchet
validation, bounded live URL validation (with SSRF prevention), authoritative DOI
verification, and incremental semantic duplicate screening into deterministic JSON
and bounded Markdown reports.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.pr_change_detector import GitHistoryError, detect_pr_dataset_changes  # noqa: E402
from scripts.pr_doi_validator import (  # noqa: E402
    DOI_CROSSREF_UNAVAILABLE,
    DOI_DATACITE_ONLY,
    DOI_INCONCLUSIVE,
    DOI_INVALID_SYNTAX,
    DOI_METADATA_MISMATCH,
    DOI_NOT_FOUND,
    DOI_RATE_LIMITED,
    verify_changed_dois,
)
from scripts.pr_duplicate_screener import (  # noqa: E402
    load_catalog_records,
    load_catalog_records_from_git,
    screen_incremental_duplicates,
)
from scripts.pr_url_validator import (  # noqa: E402
    OUTCOME_ACCESS_RESTRICTED,
    OUTCOME_AUTH_REQUIRED,
    OUTCOME_CONFIRMED_MISSING,
    OUTCOME_INCONCLUSIVE,
    OUTCOME_INVALID_URL,
    OUTCOME_RATE_LIMITED,
    OUTCOME_TEMP_UNAVAILABLE,
    OUTCOME_UNSAFE_URL,
    validate_changed_urls,
)
from scripts.validate_datasets import (  # noqa: E402
    DEFAULT_BASELINE_PATH,
    DEFAULT_DATA_DIR,
    DEFAULT_SCHEMA_PATH,
    validate_all_datasets,
)

REPORT_SCHEMA_VERSION = "1.0"
MAX_MARKDOWN_REPORT_CHARS = 32000

SEVERITY_POLICY: dict[str, dict[str, str]] = {
    "blocking": {
        "invalid_schema": "Fatal schema validation error in dataset record.",
        "unauthorized_baseline_expansion": "New ratchetable quality violations introduced without authorization.",
        "duplicate_dataset_id_or_slug": "Exact dataset ID or slug collision detected in catalog.",
        "unsafe_url": "URL or redirect target blocked by SSRF security policy.",
        "invalid_url": "Malformed URL syntax in dataset metadata.",
        "invalid_doi_syntax": "Citation DOI does not conform to valid 10.xxxx/... syntax.",
        "missing_git_history": "Required immutable Git base/head commit history could not be resolved.",
    },
    "review": {
        "confirmed_missing_url": "URL returned HTTP 404/410; requires human verification.",
        "access_restricted_url": "URL returned HTTP 403; may be bot-protected or credentialed.",
        "authentication_required_url": "URL returned HTTP 401; dataset may require institutional login.",
        "doi_not_found": "DOI not found in Handle API, Crossref, or DataCite (may be newly minted or typo).",
        "doi_metadata_mismatch": "Registry metadata differs significantly from declared paper_title/dataset name.",
        "datacite_only_doi": "DOI resolved via DataCite only; confirm dataset vs paper citation.",
        "potential_semantic_duplicate": "Candidate semantic duplicate requiring curator inspection.",
        "sensitive_identity_change": "Dataset ID or slug modified, renamed, or deleted.",
        "potentially_destructive_change": "Dataset deleted or significant metadata/references removed.",
        "uncertain_licensing_or_claims": "Modified or added record has unknown license status or unverified claims.",
    },
    "inconclusive": {
        "temporarily_unavailable_url": "External host returned 5xx or timed out; not treated as dead.",
        "rate_limited_url": "External host returned HTTP 429 rate limit.",
        "inconclusive_url": "DNS failure, redirect limit exceeded, or unreadable response.",
        "crossref_unavailable": "Crossref API temporarily unavailable.",
        "rate_limited_doi": "DOI registry returned HTTP 429 rate limit.",
        "inconclusive_doi": "DOI check inconclusive due to transient external error.",
    },
}


def run_scientific_premerge_review(
    repo_root: Path,
    base_sha: str,
    head_sha: str = "HEAD",
    evaluated_merge_sha: str | None = None,
    pr_number: int | None = None,
    run_id: int | None = None,
    run_attempt: int | None = None,
    datasets_dir: Path | None = None,
    schema_path: Path | None = None,
    baseline_path: Path | None = None,
    skip_network: bool = False,
    url_opener: Any = None,
    doi_opener: Any = None,
) -> dict[str, Any]:
    """Execute the full Phase 5 scientific pre-merge audit pipeline."""
    start_time = time.monotonic()
    resolved_merge_sha = evaluated_merge_sha or head_sha
    ds_dir = datasets_dir or (repo_root / "data" / "datasets" if repo_root != REPO_ROOT else DEFAULT_DATA_DIR)
    sch_path = schema_path or (repo_root / "schemas" / "dataset.v1.schema.json" if repo_root != REPO_ROOT else DEFAULT_SCHEMA_PATH)
    base_path = baseline_path or (repo_root / "data" / "legacy-baseline.json" if repo_root != REPO_ROOT else DEFAULT_BASELINE_PATH)

    blocking_findings: list[dict[str, Any]] = []
    review_findings: list[dict[str, Any]] = []
    inconclusive_findings: list[dict[str, Any]] = []
    external_limitations: list[str] = []

    # 1. Immutable Change Detection & Field-Level Diff
    try:
        change_report = detect_pr_dataset_changes(
            repo_root,
            base_sha=base_sha,
            head_sha=head_sha,
            evaluated_merge_sha=resolved_merge_sha if resolved_merge_sha != "WORKTREE" else None,
        )
    except GitHistoryError as exc:
        blocking_findings.append(
            {
                "category": "missing_git_history",
                "dataset_id": "<repository>",
                "message": str(exc),
            }
        )
        change_report = {
            "base_sha": base_sha,
            "effective_base_sha": base_sha,
            "head_sha": head_sha,
            "evaluated_merge_sha": resolved_merge_sha,
            "has_dataset_changes": False,
            "counts": {"added": 0, "modified": 0, "deleted": 0, "renamed": 0, "total_affected": 0},
            "affected_dataset_ids": [],
            "dataset_diffs": [],
            "added_or_changed_urls": [],
            "removed_urls": [],
            "changed_dois": [],
        }

    affected_ids = set(change_report.get("affected_dataset_ids", []))

    for ds_diff in change_report.get("dataset_diffs", []):
        did = ds_diff.get("dataset_id", "")
        cats = set(ds_diff.get("categories", []))
        if "sensitive_identity" in cats:
            review_findings.append(
                {
                    "category": "sensitive_identity_change",
                    "dataset_id": did,
                    "message": f"Sensitive identity change ({ds_diff.get('change_type')}) on '{did}'.",
                }
            )
        if "potentially_destructive" in cats:
            review_findings.append(
                {
                    "category": "potentially_destructive_change",
                    "dataset_id": did,
                    "message": f"Potentially destructive change detected on '{did}'.",
                }
            )
        for fc in ds_diff.get("field_changes", []):
            if fc.get("field") == "license.status" and fc.get("new") in ("unknown", "unspecified_by_source"):
                review_findings.append(
                    {
                        "category": "uncertain_licensing_or_claims",
                        "dataset_id": did,
                        "message": f"License status set to '{fc.get('new')}' on '{did}'.",
                    }
                )

    # 2. Schema & Ratchet Validation
    val_total, val_passed, val_findings, val_metrics = validate_all_datasets(
        data_dir=ds_dir,
        schema_path=sch_path,
        baseline_path=base_path,
        trusted_base=base_sha if not any(f["category"] == "missing_git_history" for f in blocking_findings) else None,
        ratchet=True,
        return_findings=True,
        repo_root=repo_root,
    )
    fatal_count = int(val_metrics.get("fatal_errors", 0))
    new_viol_count = int(val_metrics.get("new_violations", 0))

    if fatal_count > 0:
        for vf in val_findings:
            if getattr(vf, "severity", "") in ("fatal", "fatal_error") or getattr(vf, "blocking", False):
                blocking_findings.append(
                    {
                        "category": "invalid_schema",
                        "dataset_id": getattr(vf, "dataset_id", "<unknown>"),
                        "message": f"[{getattr(vf, 'rule_id', 'SCHEMA')}] {getattr(vf, 'message', '')}",
                    }
                )
        if not any(f["category"] == "invalid_schema" for f in blocking_findings):
            blocking_findings.append(
                {
                    "category": "invalid_schema",
                    "dataset_id": "<catalog>",
                    "message": f"Validation reported {fatal_count} fatal error(s).",
                }
            )

    if new_viol_count > 0:
        blocking_findings.append(
            {
                "category": "unauthorized_baseline_expansion",
                "dataset_id": "<catalog>",
                "message": f"Detected {new_viol_count} new ratchetable quality violation(s) beyond legacy baseline.",
            }
        )

    # 3. Live URL Validation (added/changed URLs only)
    url_entries = change_report.get("added_or_changed_urls", [])
    if skip_network:
        url_report = {
            "checked_count": 0,
            "summary": {},
            "results": [],
            "skipped": True,
        }
        if url_entries:
            external_limitations.append("Live URL validation skipped (--skip-network).")
    else:
        url_report = validate_changed_urls(url_entries, opener=url_opener)
        for item in url_report.get("results", []):
            outcome = item.get("outcome")
            dids = ", ".join(item.get("dataset_ids", [])) or "<unknown>"
            u = item.get("url", "")
            if outcome == OUTCOME_UNSAFE_URL:
                blocking_findings.append(
                    {
                        "category": "unsafe_url",
                        "dataset_id": dids,
                        "message": f"SSRF blocked URL '{u}': {item.get('error')}",
                    }
                )
            elif outcome == OUTCOME_INVALID_URL:
                blocking_findings.append(
                    {
                        "category": "invalid_url",
                        "dataset_id": dids,
                        "message": f"Invalid URL '{u}': {item.get('error')}",
                    }
                )
            elif outcome == OUTCOME_CONFIRMED_MISSING:
                review_findings.append(
                    {
                        "category": "confirmed_missing_url",
                        "dataset_id": dids,
                        "message": f"URL returned HTTP {item.get('status_code')}: {u}",
                    }
                )
            elif outcome == OUTCOME_ACCESS_RESTRICTED:
                review_findings.append(
                    {
                        "category": "access_restricted_url",
                        "dataset_id": dids,
                        "message": f"URL returned HTTP 403 (access restricted): {u}",
                    }
                )
            elif outcome == OUTCOME_AUTH_REQUIRED:
                review_findings.append(
                    {
                        "category": "authentication_required_url",
                        "dataset_id": dids,
                        "message": f"URL returned HTTP 401 (authentication required): {u}",
                    }
                )
            elif outcome in (OUTCOME_TEMP_UNAVAILABLE, OUTCOME_RATE_LIMITED, OUTCOME_INCONCLUSIVE):
                cat_map = {
                    OUTCOME_TEMP_UNAVAILABLE: "temporarily_unavailable_url",
                    OUTCOME_RATE_LIMITED: "rate_limited_url",
                    OUTCOME_INCONCLUSIVE: "inconclusive_url",
                }
                inconclusive_findings.append(
                    {
                        "category": cat_map[outcome],
                        "dataset_id": dids,
                        "message": f"URL check inconclusive ({outcome}) for '{u}': {item.get('error')}",
                    }
                )

    # 4. DOI Verification (added/changed DOIs only)
    doi_entries = change_report.get("changed_dois", [])
    if skip_network:
        doi_report = {
            "checked_count": 0,
            "summary": {},
            "results": [],
            "skipped": True,
        }
        if doi_entries:
            external_limitations.append("Live DOI verification skipped (--skip-network).")
    else:
        doi_report = verify_changed_dois(doi_entries, opener=doi_opener)
        for item in doi_report.get("results", []):
            outcome = item.get("outcome")
            did = item.get("dataset_id", "<unknown>")
            doi_str = item.get("raw_doi", "")
            if outcome == DOI_INVALID_SYNTAX:
                blocking_findings.append(
                    {
                        "category": "invalid_doi_syntax",
                        "dataset_id": did,
                        "message": f"Invalid DOI syntax '{doi_str}'.",
                    }
                )
            elif outcome in (DOI_NOT_FOUND, DOI_METADATA_MISMATCH, DOI_DATACITE_ONLY):
                cat_map = {
                    DOI_NOT_FOUND: "doi_not_found",
                    DOI_METADATA_MISMATCH: "doi_metadata_mismatch",
                    DOI_DATACITE_ONLY: "datacite_only_doi",
                }
                review_findings.append(
                    {
                        "category": cat_map[outcome],
                        "dataset_id": did,
                        "message": f"DOI '{doi_str}' ({outcome}): {'; '.join(item.get('notes', []))}",
                    }
                )
            elif outcome in (DOI_CROSSREF_UNAVAILABLE, DOI_RATE_LIMITED, DOI_INCONCLUSIVE):
                cat_map = {
                    DOI_CROSSREF_UNAVAILABLE: "crossref_unavailable",
                    DOI_RATE_LIMITED: "rate_limited_doi",
                    DOI_INCONCLUSIVE: "inconclusive_doi",
                }
                inconclusive_findings.append(
                    {
                        "category": cat_map[outcome],
                        "dataset_id": did,
                        "message": f"DOI '{doi_str}' ({outcome}): {'; '.join(item.get('notes', []))}",
                    }
                )

    # 5. Incremental Semantic Duplicate Screening (from evaluated_merge_sha catalog)
    if datasets_dir is None and resolved_merge_sha != "WORKTREE" and not any(
        f["category"] == "missing_git_history" for f in blocking_findings
    ):
        catalog_records = load_catalog_records_from_git(repo_root, resolved_merge_sha)
    else:
        catalog_records = load_catalog_records(ds_dir) if ds_dir.is_dir() else []
    dup_report = screen_incremental_duplicates(catalog_records, affected_ids)

    for match in dup_report.get("matches", []):
        classification = match.get("classification")
        confidence = match.get("confidence")
        pair_id = match.get("pair_id", "")
        id_a = match.get("dataset_a", {}).get("id", "")
        id_b = match.get("dataset_b", {}).get("id", "")
        ev_list = match.get("evidence_summary") or []
        reasons = "; ".join(ev_list[:3])

        # Exact ID or slug collision is blocking
        if any("Exact dataset ID" in r or "Exact dataset slug" in r for r in ev_list):
            blocking_findings.append(
                {
                    "category": "duplicate_dataset_id_or_slug",
                    "dataset_id": pair_id,
                    "message": f"Exact ID or slug collision between '{id_a}' and '{id_b}': {reasons}",
                }
            )
        elif classification == "confirmed_duplicate" or confidence in ("high", "medium"):
            review_findings.append(
                {
                    "category": "potential_semantic_duplicate",
                    "dataset_id": pair_id,
                    "message": f"[{confidence}/{classification}] Candidate duplicate '{id_a}' <-> '{id_b}': {reasons}",
                }
            )

    if blocking_findings:
        overall_status = "blocked"
    elif review_findings or inconclusive_findings:
        overall_status = "needs_review"
    else:
        overall_status = "passed"

    elapsed_ms = int((time.monotonic() - start_time) * 1000)

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "pr_number": pr_number,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "base_sha": base_sha,
        "merge_base_sha": change_report.get("effective_base_sha", base_sha),
        "head_sha": head_sha,
        "evaluated_merge_sha": resolved_merge_sha,
        "overall_status": overall_status,
        "affected_dataset_ids": sorted(affected_ids),
        "change_summary": {
            "has_dataset_changes": change_report.get("has_dataset_changes", False),
            "counts": change_report.get("counts", {}),
            "dataset_diffs": change_report.get("dataset_diffs", []),
        },
        "validator_outcome": {
            "total_checked": val_total,
            "total_passed": val_passed,
            "fatal_errors": fatal_count,
            "new_violations": new_viol_count,
            "baseline_violations": int(val_metrics.get("baseline_violations", 0)),
        },
        "url_validation": url_report,
        "doi_validation": doi_report,
        "duplicate_screening": dup_report,
        "blocking_findings": blocking_findings,
        "review_findings": review_findings,
        "inconclusive_findings": inconclusive_findings,
        "resource_usage": {
            "total_elapsed_ms": elapsed_ms,
            "url_requests": url_report.get("requests_made", url_report.get("checked_count", 0)),
            "doi_requests": doi_report.get("requests_made", doi_report.get("checked_count", 0)),
            "duplicate_candidates_generated": dup_report.get("candidate_pairs_generated", 0),
            "duplicate_comparisons": dup_report.get("comparisons_evaluated", 0),
        },
        "external_service_limitations": external_limitations,
    }


def render_markdown_report(report: dict[str, Any], max_chars: int = MAX_MARKDOWN_REPORT_CHARS) -> str:
    """Render a bounded, deterministic Markdown PR review summary."""
    status = report.get("overall_status", "unknown").upper()
    status_badge = {"PASSED": "PASS", "NEEDS_REVIEW": "REVIEW REQUIRED", "BLOCKED": "BLOCKED"}.get(status, status)

    lines: list[str] = [
        f"## OpenDatasets Scientific Pre-Merge Review — `{status_badge}`",
        "",
        f"- **Evaluated Base SHA:** `{report.get('base_sha')}`",
        f"- **Evaluated Head SHA:** `{report.get('head_sha')}`",
        f"- **Affected Datasets:** `{len(report.get('affected_dataset_ids', []))}`",
    ]
    if report.get("pr_number") is not None:
        lines.append(f"- **Pull Request:** #{report.get('pr_number')}")

    val = report.get("validator_outcome", {})
    url_val = report.get("url_validation", {})
    doi_val = report.get("doi_validation", {})
    dup = report.get("duplicate_screening", {})
    res = report.get("resource_usage", {})

    lines.extend(
        [
            "",
            "### Quality & Verification Summary",
            "| Check | Outcome | Details |",
            "| :--- | :--- | :--- |",
            f"| Schema & Ratchet | {'PASS' if val.get('fatal_errors', 0) == 0 and val.get('new_violations', 0) == 0 else 'FAIL'} | {val.get('total_checked', 0)} checked, {val.get('fatal_errors', 0)} fatal, {val.get('new_violations', 0)} new violations, {val.get('baseline_violations', 0)} baseline |",
            f"| Live URL Validation | {url_val.get('checked_count', 0)} checked | {json.dumps(url_val.get('summary', {}), sort_keys=True)} |",
            f"| DOI Verification | {doi_val.get('checked_count', 0)} checked | {json.dumps(doi_val.get('summary', {}), sort_keys=True)} |",
            f"| Semantic Duplicates | {dup.get('matches_count', 0)} matches | {dup.get('comparisons_evaluated', 0)} incremental comparisons ({dup.get('elapsed_ms', 0)} ms) |",
        ]
    )

    for title, key in (
        ("Blocking Findings", "blocking_findings"),
        ("Scientific Review Findings", "review_findings"),
        ("Inconclusive External Checks", "inconclusive_findings"),
    ):
        items = report.get(key, [])
        if items:
            lines.extend(["", f"### {title} ({len(items)})"])
            for item in items[:25]:
                lines.append(f"- **[{item.get('category')}]** `{item.get('dataset_id')}`: {item.get('message')}")
            if len(items) > 25:
                lines.append(f"- ... and {len(items) - 25} more item(s) (see JSON artifact).")

    diffs = report.get("change_summary", {}).get("dataset_diffs", [])
    if diffs:
        lines.extend(["", f"### Field-Level Changes ({len(diffs)} dataset(s))"])
        for d in diffs[:20]:
            cats = ", ".join(d.get("categories", [])) or "none"
            changed_fields = ", ".join(fc.get("field", "") for fc in d.get("field_changes", [])[:8])
            lines.append(
                f"- `{d.get('dataset_id')}` ({d.get('change_type')}; `{cats}`): {changed_fields or 'formatting only'}"
            )
        if len(diffs) > 20:
            lines.append(f"- ... and {len(diffs) - 20} more dataset(s).")

    lines.extend(
        [
            "",
            f"_Resource usage: {res.get('total_elapsed_ms', 0)} ms total | "
            f"{res.get('url_requests', 0)} URL checks | {res.get('doi_requests', 0)} DOI checks | "
            f"{res.get('duplicate_comparisons', 0)} duplicate comparisons._",
        ]
    )

    text = "\n".join(lines) + "\n"
    if len(text) > max_chars:
        text = text[: max_chars - 64] + "\n\n... (truncated to respect comment size budget)\n"
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run Phase 5 scientific pre-merge review")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--base-sha", required=True, help="Trusted immutable base commit SHA")
    parser.add_argument("--head-sha", default="HEAD", help="Contributor head commit SHA")
    parser.add_argument("--merge-sha", default=None, help="Evaluated merge commit SHA")
    parser.add_argument("--pr-number", type=int, default=None)
    parser.add_argument("--run-id", type=int, default=None)
    parser.add_argument("--run-attempt", type=int, default=None)
    parser.add_argument("--output-dir", type=Path, default=Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "audit-reports")
    parser.add_argument("--summary-file", type=Path, default=None)
    parser.add_argument("--skip-network", action="store_true")
    args = parser.parse_args(argv)

    report = run_scientific_premerge_review(
        repo_root=args.repo_root,
        base_sha=args.base_sha,
        head_sha=args.head_sha,
        evaluated_merge_sha=args.merge_sha,
        pr_number=args.pr_number,
        run_id=args.run_id,
        run_attempt=args.run_attempt,
        skip_network=args.skip_network,
    )
    md_text = render_markdown_report(report)

    args.output_dir.mkdir(parents=True, exist_ok=True)
    json_path = args.output_dir / "pr-scientific-review.json"
    md_path = args.output_dir / "pr-scientific-review.md"
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")

    report["resource_usage"]["json_bytes"] = json_path.stat().st_size
    report["resource_usage"]["md_bytes"] = md_path.stat().st_size
    json_path.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    if args.summary_file:
        with open(args.summary_file, "a", encoding="utf-8") as fp:
            fp.write(md_text + "\n")

    print(f"[SCIENTIFIC REVIEW] status={report['overall_status']} blocking={len(report['blocking_findings'])} review={len(report['review_findings'])} inconclusive={len(report['inconclusive_findings'])}")
    return 1 if report["blocking_findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
