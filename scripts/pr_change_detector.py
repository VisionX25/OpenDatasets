#!/usr/bin/env python3
"""Dataset change detection and scientific field-level diff engine for Phase 5.

Uses immutable Git commit references (base SHA and head SHA) to detect added,
modified, deleted, and renamed dataset records and produce a structured
field-level scientific diff.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.detect_dataset_changes import is_valid_commit  # noqa: E402
from scripts.validation_helpers import normalize_doi  # noqa: E402

DATASETS_PREFIX = "data/datasets/"

TRACKED_FIELDS: tuple[str, ...] = (
    "id",
    "slug",
    "name",
    "description",
    "publisher",
    "modalities",
    "tasks",
    "tags",
    "languages",
    "license",
    "sample_count",
    "breakdown",
    "homepage_url",
    "source_references",
    "citation",
    "dates",
    "provenance",
    "verification",
    "size",
    "geographic_coverage",
)


class GitHistoryError(RuntimeError):
    """Raised when required immutable Git history cannot be resolved."""


def _git_show_json(repo_root: Path, rev: str, rel_path: str) -> tuple[dict[str, Any] | None, str | None]:
    """Read and parse a JSON file at a specific Git revision (or WORKTREE)."""
    if rev == "WORKTREE":
        full_path = repo_root / rel_path
        if not full_path.is_file():
            return None, None
        raw = full_path.read_text(encoding="utf-8")
        return json.loads(raw), raw

    res = subprocess.run(
        ["git", "show", f"{rev}:{rel_path}"],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0:
        raise GitHistoryError(f"Failed to read {rel_path} at {rev}: {res.stderr.strip()}")
    return json.loads(res.stdout), res.stdout


def extract_urls_from_record(record: dict[str, Any]) -> list[dict[str, str]]:
    """Extract all schema-defined URL fields from a dataset record with field paths."""
    dataset_id = str(record.get("id") or "")
    urls: list[dict[str, str]] = []

    def _add(field_path: str, val: Any) -> None:
        if isinstance(val, str) and val.strip():
            urls.append({"dataset_id": dataset_id, "field_path": field_path, "url": val.strip()})

    _add("homepage_url", record.get("homepage_url"))

    pub = record.get("publisher")
    if isinstance(pub, dict):
        _add("publisher.url", pub.get("url"))

    lic = record.get("license")
    if isinstance(lic, dict):
        _add("license.url", lic.get("url"))

    cit = record.get("citation")
    if isinstance(cit, dict):
        _add("citation.paper_url", cit.get("paper_url"))

    src_refs = record.get("source_references")
    if isinstance(src_refs, list):
        for idx, ref in enumerate(src_refs):
            if isinstance(ref, dict):
                _add(f"source_references[{idx}].url", ref.get("url"))

    return urls


def _summarize_value(val: Any, max_len: int = 240) -> Any:
    """Bound large values for compact PR reports while preserving structure."""
    if isinstance(val, str) and len(val) > max_len:
        return val[: max_len - 3] + "..."
    return val


def compute_field_diff(
    old_record: dict[str, Any] | None,
    new_record: dict[str, Any] | None,
    old_raw: str | None = None,
    new_raw: str | None = None,
) -> dict[str, Any]:
    """Compute a structured scientific field-level diff between two dataset records."""
    if old_record is None and new_record is None:
        return {"field_changes": [], "categories": [], "added_urls": [], "removed_urls": [], "changed_dois": []}

    if old_record is None and new_record is not None:
        urls = extract_urls_from_record(new_record)
        cit = new_record.get("citation") if isinstance(new_record.get("citation"), dict) else {}
        doi_raw = cit.get("doi") if isinstance(cit, dict) else None
        changed_dois = []
        if isinstance(doi_raw, str) and doi_raw.strip():
            changed_dois.append(
                {
                    "dataset_id": str(new_record.get("id") or ""),
                    "dataset_name": str(new_record.get("name") or ""),
                    "old_doi": None,
                    "new_doi": doi_raw.strip(),
                    "normalized_doi": normalize_doi(doi_raw),
                    "citation": cit,
                }
            )
        return {
            "field_changes": [
                {"field": f, "old": None, "new": _summarize_value(new_record.get(f))}
                for f in TRACKED_FIELDS
                if f in new_record
            ],
            "categories": ["scientific_metadata"],
            "added_urls": urls,
            "removed_urls": [],
            "changed_dois": changed_dois,
        }

    if old_record is not None and new_record is None:
        urls = extract_urls_from_record(old_record)
        return {
            "field_changes": [{"field": "record", "old": old_record.get("id"), "new": None}],
            "categories": ["sensitive_identity", "potentially_destructive"],
            "added_urls": [],
            "removed_urls": urls,
            "changed_dois": [],
        }

    assert old_record is not None and new_record is not None

    if old_record == new_record:
        if old_raw is not None and new_raw is not None and old_raw != new_raw:
            return {
                "field_changes": [],
                "categories": ["formatting_only"],
                "added_urls": [],
                "removed_urls": [],
                "changed_dois": [],
            }
        return {
            "field_changes": [],
            "categories": [],
            "added_urls": [],
            "removed_urls": [],
            "changed_dois": [],
        }

    field_changes: list[dict[str, Any]] = []
    changed_field_names: set[str] = set()
    all_keys = sorted(set(old_record.keys()) | set(new_record.keys()))
    for key in all_keys:
        old_val = old_record.get(key)
        new_val = new_record.get(key)
        if old_val != new_val:
            changed_field_names.add(key)
            field_changes.append(
                {
                    "field": key,
                    "old": _summarize_value(old_val),
                    "new": _summarize_value(new_val),
                }
            )

    # Highlight sub-fields requested by scientific review policy
    old_lic = old_record.get("license") if isinstance(old_record.get("license"), dict) else {}
    new_lic = new_record.get("license") if isinstance(new_record.get("license"), dict) else {}
    if old_lic.get("commercial_use") != new_lic.get("commercial_use"):
        field_changes.append(
            {
                "field": "license.commercial_use",
                "old": old_lic.get("commercial_use"),
                "new": new_lic.get("commercial_use"),
            }
        )
    if old_lic.get("status") != new_lic.get("status"):
        field_changes.append(
            {
                "field": "license.status",
                "old": old_lic.get("status"),
                "new": new_lic.get("status"),
            }
        )

    # URL diff
    old_urls = extract_urls_from_record(old_record)
    new_urls = extract_urls_from_record(new_record)
    old_url_set = {u["url"] for u in old_urls}
    new_url_set = {u["url"] for u in new_urls}
    added_urls = [u for u in new_urls if u["url"] not in old_url_set]
    removed_urls = [u for u in old_urls if u["url"] not in new_url_set]

    # DOI diff
    old_cit = old_record.get("citation") if isinstance(old_record.get("citation"), dict) else {}
    new_cit = new_record.get("citation") if isinstance(new_record.get("citation"), dict) else {}
    old_doi = old_cit.get("doi") if isinstance(old_cit.get("doi"), str) else None
    new_doi = new_cit.get("doi") if isinstance(new_cit.get("doi"), str) else None
    changed_dois: list[dict[str, Any]] = []
    if (old_doi or "").strip() != (new_doi or "").strip() and new_doi and new_doi.strip():
        changed_dois.append(
            {
                "dataset_id": str(new_record.get("id") or ""),
                "dataset_name": str(new_record.get("name") or ""),
                "old_doi": old_doi.strip() if old_doi else None,
                "new_doi": new_doi.strip(),
                "normalized_doi": normalize_doi(new_doi),
                "citation": new_cit,
            }
        )

    # Categorize change
    categories: list[str] = []
    if changed_field_names & {"id", "slug"}:
        categories.append("sensitive_identity")

    destructive = False
    old_refs = old_record.get("source_references") or []
    new_refs = new_record.get("source_references") or []
    if isinstance(old_refs, list) and isinstance(new_refs, list) and len(new_refs) < len(old_refs):
        destructive = True
    old_desc = old_record.get("description") or ""
    new_desc = new_record.get("description") or ""
    if isinstance(old_desc, str) and isinstance(new_desc, str) and len(old_desc) > 40 and len(new_desc) < len(old_desc) * 0.5:
        destructive = True
    if destructive:
        categories.append("potentially_destructive")

    mechanical_only_fields = {"tags", "languages", "dates"}
    if changed_field_names and changed_field_names.issubset(mechanical_only_fields):
        categories.append("mechanical_normalization")
    elif changed_field_names - {"id", "slug"}:
        categories.append("scientific_metadata")

    return {
        "field_changes": field_changes,
        "categories": categories,
        "added_urls": added_urls,
        "removed_urls": removed_urls,
        "changed_dois": changed_dois,
    }


def _is_ancestor(repo_root: Path, ancestor: str, descendant: str) -> bool:
    """Return True if ancestor commit is an ancestor of descendant commit."""
    res = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        cwd=repo_root,
        capture_output=True,
    )
    return res.returncode == 0


def verify_evaluated_merge_commit(
    repo_root: Path,
    base_sha: str,
    head_sha: str,
    evaluated_merge_sha: str,
) -> None:
    """Verify that evaluated_merge_sha is a valid commit descending from both base_sha and head_sha."""
    if not is_valid_commit(repo_root, evaluated_merge_sha):
        raise GitHistoryError(f"Evaluated merge SHA '{evaluated_merge_sha}' is missing or invalid in Git history.")
    if not _is_ancestor(repo_root, base_sha, evaluated_merge_sha):
        raise GitHistoryError(
            f"Evaluated merge SHA '{evaluated_merge_sha}' does not descend from base SHA '{base_sha}'."
        )
    if not _is_ancestor(repo_root, head_sha, evaluated_merge_sha):
        raise GitHistoryError(
            f"Evaluated merge SHA '{evaluated_merge_sha}' does not descend from head SHA '{head_sha}'."
        )


def resolve_merge_base(repo_root: Path, base_sha: str, head_sha: str) -> str:
    """Resolve immutable merge-base between base_sha and head_sha."""
    head_rev = "HEAD" if head_sha == "WORKTREE" else head_sha
    res = subprocess.run(
        ["git", "merge-base", base_sha, head_rev],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if res.returncode != 0 or not res.stdout.strip():
        raise GitHistoryError(f"Could not resolve merge-base between '{base_sha}' and '{head_rev}'.")
    return res.stdout.strip()


def detect_pr_dataset_changes(
    repo_root: Path,
    base_sha: str,
    head_sha: str = "HEAD",
    evaluated_merge_sha: str | None = None,
) -> dict[str, Any]:
    """Detect dataset record changes and field-level diffs between two immutable Git commits."""
    if not base_sha or not is_valid_commit(repo_root, base_sha):
        raise GitHistoryError(f"Base commit SHA '{base_sha}' is missing or invalid in local Git history.")
    if head_sha != "WORKTREE" and (not head_sha or not is_valid_commit(repo_root, head_sha)):
        raise GitHistoryError(f"Head commit SHA '{head_sha}' is missing or invalid in local Git history.")

    resolved_merge = evaluated_merge_sha
    if resolved_merge is not None and head_sha != "WORKTREE":
        verify_evaluated_merge_commit(repo_root, base_sha, head_sha, resolved_merge)

    effective_base = resolve_merge_base(repo_root, base_sha, head_sha)
    diff_cmd = ["git", "diff", "--name-status", "-M", effective_base]
    if head_sha != "WORKTREE":
        diff_cmd.append(head_sha)
    diff_cmd.extend(["--", DATASETS_PREFIX])

    res = subprocess.run(diff_cmd, cwd=repo_root, capture_output=True, text=True, check=True)

    added: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    renamed: list[dict[str, str]] = []
    dataset_diffs: list[dict[str, Any]] = []
    all_added_urls: list[dict[str, str]] = []
    all_removed_urls: list[dict[str, str]] = []
    all_changed_dois: list[dict[str, Any]] = []

    for line in sorted(res.stdout.splitlines()):
        line = line.strip()
        if not line:
            continue
        parts = line.split("\t")
        status = parts[0]

        if status.startswith("R") and len(parts) >= 3:
            old_path, new_path = parts[1], parts[2]
            if not (old_path.endswith(".json") or new_path.endswith(".json")):
                continue
            renamed.append({"old_path": old_path, "new_path": new_path})
            old_rec, old_raw = _git_show_json(repo_root, effective_base, old_path)
            new_rec, new_raw = _git_show_json(repo_root, head_sha, new_path)
            diff_info = compute_field_diff(old_rec, new_rec, old_raw, new_raw)
            cats = sorted(set(diff_info["categories"]) | {"sensitive_identity"})
            did = (new_rec or old_rec or {}).get("id") or Path(new_path).stem
            dataset_diffs.append(
                {
                    "dataset_id": did,
                    "change_type": "renamed",
                    "old_path": old_path,
                    "path": new_path,
                    "categories": cats,
                    "field_changes": diff_info["field_changes"],
                }
            )
            all_added_urls.extend(diff_info["added_urls"])
            all_removed_urls.extend(diff_info["removed_urls"])
            all_changed_dois.extend(diff_info["changed_dois"])
            continue

        rel_path = parts[1]
        if not rel_path.endswith(".json"):
            continue

        if status == "A":
            added.append(rel_path)
            new_rec, new_raw = _git_show_json(repo_root, head_sha, rel_path)
            diff_info = compute_field_diff(None, new_rec, None, new_raw)
            did = (new_rec or {}).get("id") or Path(rel_path).stem
            dataset_diffs.append(
                {
                    "dataset_id": did,
                    "change_type": "added",
                    "path": rel_path,
                    "categories": diff_info["categories"],
                    "field_changes": diff_info["field_changes"],
                }
            )
            all_added_urls.extend(diff_info["added_urls"])
            all_changed_dois.extend(diff_info["changed_dois"])
        elif status == "M":
            modified.append(rel_path)
            old_rec, old_raw = _git_show_json(repo_root, effective_base, rel_path)
            new_rec, new_raw = _git_show_json(repo_root, head_sha, rel_path)
            diff_info = compute_field_diff(old_rec, new_rec, old_raw, new_raw)
            did = (new_rec or old_rec or {}).get("id") or Path(rel_path).stem
            dataset_diffs.append(
                {
                    "dataset_id": did,
                    "change_type": "modified",
                    "path": rel_path,
                    "categories": diff_info["categories"],
                    "field_changes": diff_info["field_changes"],
                }
            )
            all_added_urls.extend(diff_info["added_urls"])
            all_removed_urls.extend(diff_info["removed_urls"])
            all_changed_dois.extend(diff_info["changed_dois"])
        elif status == "D":
            deleted.append(rel_path)
            old_rec, old_raw = _git_show_json(repo_root, effective_base, rel_path)
            diff_info = compute_field_diff(old_rec, None, old_raw, None)
            did = (old_rec or {}).get("id") or Path(rel_path).stem
            dataset_diffs.append(
                {
                    "dataset_id": did,
                    "change_type": "deleted",
                    "path": rel_path,
                    "categories": diff_info["categories"],
                    "field_changes": diff_info["field_changes"],
                }
            )
            all_removed_urls.extend(diff_info["removed_urls"])

    affected_dataset_ids = sorted({d["dataset_id"] for d in dataset_diffs})

    return {
        "base_sha": base_sha,
        "effective_base_sha": effective_base,
        "head_sha": head_sha,
        "evaluated_merge_sha": resolved_merge or head_sha,
        "has_dataset_changes": bool(dataset_diffs),
        "counts": {
            "added": len(added),
            "modified": len(modified),
            "deleted": len(deleted),
            "renamed": len(renamed),
            "total_affected": len(affected_dataset_ids),
        },
        "added_files": added,
        "modified_files": modified,
        "deleted_files": deleted,
        "renamed_files": renamed,
        "affected_dataset_ids": affected_dataset_ids,
        "dataset_diffs": dataset_diffs,
        "added_or_changed_urls": all_added_urls,
        "removed_urls": all_removed_urls,
        "changed_dois": all_changed_dois,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Detect dataset changes and field-level diffs between Git commits")
    parser.add_argument("--repo-root", type=Path, default=REPO_ROOT)
    parser.add_argument("--base-sha", required=True, help="Immutable base commit SHA")
    parser.add_argument("--head-sha", default="HEAD", help="Immutable head commit SHA (or WORKTREE)")
    parser.add_argument("--output-json", type=Path, default=None, help="Optional path to write JSON report")
    args = parser.parse_args(argv)

    try:
        report = detect_pr_dataset_changes(args.repo_root, args.base_sha, args.head_sha)
    except GitHistoryError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    if args.output_json:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        args.output_json.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    else:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
