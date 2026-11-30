"""Unit tests for scripts/verify_production_catalog.py."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.verify_production_catalog import verify_catalog_integrity


def test_verify_catalog_integrity_valid(tmp_path: Path) -> None:
    """Verify that a valid catalog matching source dataset records passes cleanly."""
    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    catalog_path = tmp_path / "catalog.json"

    records = [
        {"id": "dataset-1", "name": "Dataset One"},
        {"id": "dataset-2", "name": "Dataset Two"},
        {"id": "dataset-3", "name": "Dataset Three"},
    ]
    for r in records:
        (datasets_dir / f"{r['id']}.json").write_text(json.dumps(r), encoding="utf-8")

    catalog_path.write_text(json.dumps(records), encoding="utf-8")

    code = verify_catalog_integrity(datasets_dir, catalog_path)
    assert code == 0


def test_verify_catalog_integrity_duplicate_catalog_entry(tmp_path: Path) -> None:
    """Verify that duplicate entries in production catalog are detected and rejected."""
    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    catalog_path = tmp_path / "catalog.json"

    records = [
        {"id": "dataset-1", "name": "Dataset One"},
        {"id": "dataset-2", "name": "Dataset Two"},
    ]
    for r in records:
        (datasets_dir / f"{r['id']}.json").write_text(json.dumps(r), encoding="utf-8")

    # Catalog contains duplicate item
    catalog_with_duplicate = [
        {"id": "dataset-1", "name": "Dataset One"},
        {"id": "dataset-2", "name": "Dataset Two"},
        {"id": "dataset-1", "name": "Dataset One Duplicate"},
    ]
    catalog_path.write_text(json.dumps(catalog_with_duplicate), encoding="utf-8")

    code = verify_catalog_integrity(datasets_dir, catalog_path)
    assert code != 0


def test_verify_catalog_integrity_id_mismatch(tmp_path: Path) -> None:
    """Verify that ID discrepancies between source files and catalog are rejected."""
    datasets_dir = tmp_path / "datasets"
    datasets_dir.mkdir()
    catalog_path = tmp_path / "catalog.json"

    records_source = [
        {"id": "dataset-1", "name": "Dataset One"},
        {"id": "dataset-2", "name": "Dataset Two"},
    ]
    for r in records_source:
        (datasets_dir / f"{r['id']}.json").write_text(json.dumps(r), encoding="utf-8")

    records_catalog = [
        {"id": "dataset-1", "name": "Dataset One"},
        {"id": "dataset-different", "name": "Dataset Different"},
    ]
    catalog_path.write_text(json.dumps(records_catalog), encoding="utf-8")

    code = verify_catalog_integrity(datasets_dir, catalog_path)
    assert code != 0
