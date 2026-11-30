#!/usr/bin/env python3
"""Incremental semantic duplicate screening for PR-affected datasets (Phase 5).

Reuses the Phase 3 lossless candidate blocking and scientific duplicate predicates
from audit_semantic_duplicates.py, evaluating only pairs involving at least one
affected dataset record while preserving 100% equivalence with the affected-record
subset of the full brute-force reference output.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_semantic_duplicates import (  # noqa: E402
    CandidatePairMatch,
    evaluate_candidate_pair,
    generate_candidate_pairs,
)


def load_catalog_records(datasets_dir: Path) -> list[dict[str, Any]]:
    """Load all dataset JSON records from datasets_dir deterministically."""
    records: list[dict[str, Any]] = []
    for path in sorted(datasets_dir.glob("*.json")):
        with open(path, encoding="utf-8") as fp:
            records.append(json.load(fp))
    return records


def load_catalog_records_from_git(repo_root: Path, rev: str) -> list[dict[str, Any]]:
    """Load all dataset JSON records directly from an immutable Git revision."""
    ls_res = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", rev, "--", "data/datasets/"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    records: list[dict[str, Any]] = []
    for rel_path in sorted(ls_res.stdout.splitlines()):
        rel_path = rel_path.strip()
        if not rel_path.endswith(".json"):
            continue
        show_res = subprocess.run(
            ["git", "show", f"{rev}:{rel_path}"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=True,
        )
        records.append(json.loads(show_res.stdout))
    return records


def screen_incremental_duplicates(
    datasets: list[dict[str, Any]],
    affected_ids: set[str],
    fuzzy_threshold: float = 0.80,
    token_threshold: float = 0.65,
) -> dict[str, Any]:
    """Screen affected_ids against the full catalog and each other without evaluating unchanged pairs."""
    start = time.monotonic()
    sorted_datasets = sorted(datasets, key=lambda d: str(d.get("id") or ""))
    total_records = len(sorted_datasets)

    if not affected_ids or total_records < 2:
        return {
            "total_catalog_records": total_records,
            "affected_records_count": len(affected_ids),
            "candidate_pairs_generated": 0,
            "comparisons_evaluated": 0,
            "matches_count": 0,
            "confidence_distribution": {"high": 0, "medium": 0, "low": 0},
            "classification_distribution": {},
            "matches": [],
            "elapsed_ms": int((time.monotonic() - start) * 1000),
        }

    affected_indices = {i for i, d in enumerate(sorted_datasets) if d.get("id") in affected_ids}

    candidate_indices = generate_candidate_pairs(
        sorted_datasets,
        fuzzy_threshold=fuzzy_threshold,
        token_threshold=token_threshold,
    )

    # Evaluate only pairs involving at least one affected record
    filtered_pairs = sorted(
        (i, j) for (i, j) in candidate_indices if i in affected_indices or j in affected_indices
    )

    matches: list[CandidatePairMatch] = []
    for i, j in filtered_pairs:
        match = evaluate_candidate_pair(
            record_a=sorted_datasets[i],
            record_b=sorted_datasets[j],
            fuzzy_threshold=fuzzy_threshold,
            token_threshold=token_threshold,
        )
        if match is not None:
            matches.append(match)

    confidence_order = {"high": 0, "medium": 1, "low": 2}
    matches.sort(key=lambda m: (confidence_order.get(m.confidence, 99), m.pair_id))

    confidence_counts = Counter(m.confidence for m in matches)
    classification_counts = Counter(m.classification for m in matches)

    return {
        "total_catalog_records": total_records,
        "affected_records_count": len(affected_indices),
        "candidate_pairs_generated": len(candidate_indices),
        "comparisons_evaluated": len(filtered_pairs),
        "matches_count": len(matches),
        "confidence_distribution": {
            "high": confidence_counts.get("high", 0),
            "medium": confidence_counts.get("medium", 0),
            "low": confidence_counts.get("low", 0),
        },
        "classification_distribution": dict(sorted(classification_counts.items())),
        "matches": [m.to_dict() for m in matches],
        "elapsed_ms": int((time.monotonic() - start) * 1000),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Incremental semantic duplicate screening for affected datasets")
    parser.add_argument("--datasets-dir", type=Path, default=REPO_ROOT / "data" / "datasets")
    parser.add_argument("--affected-id", action="append", default=[], help="Affected dataset ID (repeatable)")
    parser.add_argument("--fuzzy-threshold", type=float, default=0.80)
    parser.add_argument("--token-threshold", type=float, default=0.65)
    args = parser.parse_args(argv)

    datasets = load_catalog_records(args.datasets_dir)
    result = screen_incremental_duplicates(
        datasets,
        set(args.affected_id),
        fuzzy_threshold=args.fuzzy_threshold,
        token_threshold=args.token_threshold,
    )
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
