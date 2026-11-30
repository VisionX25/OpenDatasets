#!/usr/bin/env python3
"""Strict verification script for OpenDatasets production catalog integrity.

Verifies:
  1. Source ID uniqueness across all data/datasets/*.json files.
  2. Equal count between source files and extracted source IDs.
  3. Production bundle catalog file existence and valid JSON array structure.
  4. Production catalog ID uniqueness across all items.
  5. Equal count between source file count and production catalog object count.
  6. Exact list equality between sorted source IDs and sorted catalog IDs.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
DEFAULT_DATASETS_DIR = REPO_ROOT / "data" / "datasets"
DEFAULT_CATALOG_PATH = REPO_ROOT / "frontend" / "dist" / "data" / "catalog.json"


def verify_catalog_integrity(datasets_dir: Path, catalog_path: Path) -> int:
    """Perform rigorous 6-point verification of source records and production catalog."""
    if not datasets_dir.is_dir():
        print(f"Error: Datasets directory does not exist at {datasets_dir}", file=sys.stderr)
        return 1

    source_files = sorted(datasets_dir.glob("*.json"))
    source_file_count = len(source_files)
    if source_file_count == 0:
        print(f"Error: No source dataset records found in {datasets_dir}", file=sys.stderr)
        return 1

    source_ids: list[str] = []
    for f in source_files:
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except Exception as err:
            print(f"Error reading source file {f.name}: {err}", file=sys.stderr)
            return 1
        item_id = data.get("id")
        if not item_id or not isinstance(item_id, str):
            print(f"Error: Source file {f.name} missing valid non-empty 'id'", file=sys.stderr)
            return 1
        source_ids.append(item_id)

    # 1. Source ID uniqueness
    source_counts = Counter(source_ids)
    source_duplicates = [id_val for id_val, count in source_counts.items() if count > 1]
    if source_duplicates:
        print(f"Error: Duplicate IDs detected in source records: {source_duplicates}", file=sys.stderr)
        return 1

    # 2. Source file count matches extracted ID count
    if len(source_ids) != source_file_count:
        print(
            f"Error: Source ID count ({len(source_ids)}) does not equal source file count ({source_file_count})",
            file=sys.stderr,
        )
        return 1

    # 3. Production catalog existence and valid structure
    if not catalog_path.is_file():
        print(f"Error: Production catalog file does not exist at {catalog_path}", file=sys.stderr)
        return 1
    if catalog_path.stat().st_size == 0:
        print(f"Error: Production catalog file at {catalog_path} is empty", file=sys.stderr)
        return 1

    try:
        catalog_data = json.loads(catalog_path.read_text(encoding="utf-8"))
    except Exception as err:
        print(f"Error parsing production catalog JSON at {catalog_path}: {err}", file=sys.stderr)
        return 1

    if not isinstance(catalog_data, list):
        print(f"Error: Production catalog JSON root must be a list, found {type(catalog_data).__name__}", file=sys.stderr)
        return 1

    catalog_ids: list[str] = []
    for idx, item in enumerate(catalog_data):
        if not isinstance(item, dict):
            print(f"Error: Production catalog item at index {idx} is not an object", file=sys.stderr)
            return 1
        cat_id = item.get("id")
        if not cat_id or not isinstance(cat_id, str):
            print(f"Error: Production catalog item at index {idx} missing valid 'id'", file=sys.stderr)
            return 1
        catalog_ids.append(cat_id)

    # 4. Production catalog ID uniqueness
    catalog_counts = Counter(catalog_ids)
    catalog_duplicates = [id_val for id_val, count in catalog_counts.items() if count > 1]
    if catalog_duplicates:
        print(f"Error: Duplicate IDs detected in production catalog: {catalog_duplicates}", file=sys.stderr)
        return 1

    # 5. Equal count between source files and catalog objects
    if len(catalog_ids) != source_file_count:
        print(
            f"Error: Object count mismatch: catalog has {len(catalog_ids)} items, source has {source_file_count} files",
            file=sys.stderr,
        )
        return 1

    # 6. Exact 1:1 ID equality (not just set equality)
    sorted_source = sorted(source_ids)
    sorted_catalog = sorted(catalog_ids)
    if sorted_source != sorted_catalog:
        diff_source_not_cat = set(source_ids) - set(catalog_ids)
        diff_cat_not_source = set(catalog_ids) - set(source_ids)
        print(
            f"Error: Catalog ID list discrepancy! Missing in catalog: {diff_source_not_cat}; Unexpected in catalog: {diff_cat_not_source}",
            file=sys.stderr,
        )
        return 1

    print(
        f"[OK] Production catalog verified strictly: {len(catalog_ids)} authoritative datasets "
        f"match 1:1 with source dataset records (zero duplicates, exact identity)."
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify production catalog integrity against source records")
    parser.add_argument(
        "--datasets-dir",
        type=Path,
        default=DEFAULT_DATASETS_DIR,
        help="Path to source datasets directory (default: data/datasets)",
    )
    parser.add_argument(
        "--catalog-path",
        type=Path,
        default=DEFAULT_CATALOG_PATH,
        help="Path to production catalog.json (default: frontend/dist/data/catalog.json)",
    )
    args = parser.parse_args()
    return verify_catalog_integrity(args.datasets_dir, args.catalog_path)


if __name__ == "__main__":
    sys.exit(main())
