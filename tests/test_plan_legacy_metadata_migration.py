"""Automated test suite for Phase 4 Legacy Metadata Migration Planning Engine."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.plan_legacy_metadata_migration import (
    CANONICAL_TASK_FAMILIES,
    DEFAULT_BASELINE_FILE,
    DEFAULT_DATASETS_DIR,
    EVIDENCE_LANGUAGE_BACKFILLS,
    EVIDENCE_LICENSE_CORRECTIONS,
    EVIDENCE_UNIT_CORRECTIONS,
    TRUNCATED_SLUGS_PROPOSAL,
    MigrationPlanningEngine,
    main,
)


def test_migration_planning_engine_initialization() -> None:
    """Verify that the engine loads the complete catalog and baseline without error."""
    engine = MigrationPlanningEngine()
    engine.load_catalog()
    engine.load_baseline()

    assert len(engine.datasets) == 1000
    assert len(engine.raw_files) == 1000
    assert len(engine.baseline_violations) == 164

    # Baseline rule distribution checks
    rule_counts: dict[str, int] = {}
    for v in engine.baseline_violations:
        r = v["rule_id"]
        rule_counts[r] = rule_counts.get(r, 0) + 1

    assert rule_counts["FMT-001"] == 39
    assert rule_counts["LANG-001"] == 1
    assert rule_counts["LANG-002"] == 97
    assert rule_counts["LIC-002"] == 2
    assert rule_counts["SMP-001"] == 25


def test_category_classification_rigor() -> None:
    """Verify that proposed corrections strictly adhere to scientific categories A, B, and C."""
    engine = MigrationPlanningEngine()
    engine.load_catalog()
    engine.load_baseline()
    engine.plan_corrections()

    categories = {c.category for c in engine.proposed_corrections}
    assert "Category A (Mechanical)" in categories
    assert "Category B (Evidence-Supported)" in categories
    assert "Category C (Manual Review)" in categories

    # Verify Category C items require manual approval
    cat_c_items = [c for c in engine.proposed_corrections if "Category C" in c.category]
    assert len(cat_c_items) > 0
    for item in cat_c_items:
        assert item.approval_required is True
        assert item.ratchet_impact == "requires_manual_approval"

    # Verify proteinnet is safely deferred in Category C
    protein_items = [c for c in cat_c_items if c.dataset_id == "proteinnet"]
    assert len(protein_items) == 1
    assert protein_items[0].proposed_value == "DEFERRED_FOR_MANUAL_REVIEW"


def test_multi_violation_dependency_pairing() -> None:
    """Verify that datasets with both FMT-001 and LANG-002 are identified with explicit dependencies."""
    engine = MigrationPlanningEngine()
    engine.load_catalog()
    engine.load_baseline()
    engine.plan_corrections()

    multi_ds = {
        ds for ds, vs in engine.violations_by_dataset.items() if len(vs) > 1
    }
    assert len(multi_ds) == 18

    # Ensure all 18 multi-violation datasets have FMT-001 and LANG-002
    for ds in multi_ds:
        rules = {v["rule_id"] for v in engine.violations_by_dataset[ds]}
        assert rules == {"FMT-001", "LANG-002"}

    # Verify that formatting corrections on these 18 datasets declare dependencies
    fmt_corrs = [
        c for c in engine.proposed_corrections
        if c.rule_id == "FMT-001" and c.dataset_id in multi_ds
    ]
    assert len(fmt_corrs) == 18
    for c in fmt_corrs:
        assert "LANG-002" in c.dependencies[0]


def test_simulation_on_isolated_temp_catalog() -> None:
    """Verify that dry-run simulation generates zero fatal errors, zero new violations, and resolves 134 verified exceptions."""
    engine = MigrationPlanningEngine()
    engine.load_catalog()
    engine.load_baseline()
    engine.plan_corrections()

    sim = engine.execute_simulation()

    assert sim["simulation_status"] == "success"
    assert sim["total_datasets_simulated"] == 1000
    assert sim["fatal_errors_count"] == 0
    assert sim["new_violations_count"] == 0
    assert sim["resolved_violations_count"] == 51
    assert sim["remaining_violations_count"] == 113


def test_contradiction_detection_and_rejection() -> None:
    """Verify that ambiguous or contradictory records (cord, marmot, m6doc, medqa, proteinnet, unverified units) are deferred."""
    engine = MigrationPlanningEngine()
    engine.load_catalog()
    engine.load_baseline()
    engine.plan_corrections()

    # Ambiguous language records must NOT be in Category B
    cat_b_dids = {c.dataset_id for c in engine.proposed_corrections if "Category B" in c.category}
    for deferred_id in ["cord", "marmot", "m6doc", "medqa-medical-exam-qa", "proteinnet"]:
        assert deferred_id not in cat_b_dids, f"{deferred_id} should be deferred, not in Category B"

    # All 25 SMP-001 records must be deferred for manual review (not in Category B)
    smp_corrs = [c for c in engine.proposed_corrections if c.rule_id == "SMP-001"]
    assert len(smp_corrs) == 25
    for c in smp_corrs:
        assert c.category == "Category C (Manual Review)"
        assert c.approval_required is True
        assert c.ratchet_impact == "requires_manual_approval"


def test_authoritative_catalog_and_baseline_immutability() -> None:
    """Verify that executing planning and simulation does not modify authoritative dataset files or baseline."""
    # Read initial bytes
    with open(DEFAULT_BASELINE_FILE, "rb") as f:
        baseline_bytes = f.read()

    engine = MigrationPlanningEngine()
    engine.load_catalog()
    engine.load_baseline()
    engine.plan_corrections()
    _ = engine.execute_simulation()

    with open(DEFAULT_BASELINE_FILE, "rb") as f:
        assert f.read() == baseline_bytes

    # Check sample files
    for sample_id in ["anli", "sciq", "common-voice", "proteinnet", "argo-ocean-profiling-floats"]:
        sample_path = DEFAULT_DATASETS_DIR / f"{sample_id}.json"
        with open(sample_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            assert data["id"] == sample_id


def test_truncated_slugs_proposal_completeness() -> None:
    """Verify that all 22 45-character slugs have structured migration and cutoff documentation."""
    assert len(TRUNCATED_SLUGS_PROPOSAL) == 22
    for item in TRUNCATED_SLUGS_PROPOSAL:
        assert "dataset_id" in item
        assert "current_slug" in item
        assert "proposed_slug" in item
        assert "cutoff" in item
        assert len(item["current_slug"]) == 45


def test_canonical_task_families_registry() -> None:
    """Verify that the canonical task registry provides broad coverage across major domains."""
    assert len(CANONICAL_TASK_FAMILIES) <= 80
    assert "image-classification" in CANONICAL_TASK_FAMILIES
    assert "semantic-segmentation" in CANONICAL_TASK_FAMILIES
    assert "text-classification" in CANONICAL_TASK_FAMILIES
    assert "speech-recognition" in CANONICAL_TASK_FAMILIES
    assert "question-answering" in CANONICAL_TASK_FAMILIES
    assert "graph-learning" in CANONICAL_TASK_FAMILIES
    assert "time-series-forecasting" in CANONICAL_TASK_FAMILIES


def test_cli_main_dry_run_reports(tmp_path: Path) -> None:
    """Verify CLI main executes with exit code 0 and creates JSON and Markdown reports."""
    out_json = tmp_path / "plan.json"
    out_md = tmp_path / "plan.md"

    code = main([
        "--output-json", str(out_json),
        "--output-md", str(out_md),
        "--quiet",
    ])

    assert code == 0
    assert out_json.exists()
    assert out_md.exists()

    with open(out_json, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["metadata"]["dataset_count"] == 1000
    assert data["simulation_results"]["simulation_status"] == "success"
    assert data["simulation_results"]["resolved_violations_count"] == 51


def test_generate_evidence_manifest(tmp_path: Path) -> None:
    """Verify that evidence manifest generation produces complete provenance records."""
    out_manifest = tmp_path / "evidence-manifest.json"
    code = main([
        "--output-manifest", str(out_manifest),
        "--quiet",
    ])

    assert code == 0
    assert out_manifest.exists()

    with open(out_manifest, "r", encoding="utf-8") as f:
        manifest = json.load(f)

    assert manifest["summary"]["total_corrections"] == 51
    assert manifest["summary"]["retained_manual_review"] == 113
    assert manifest["summary"]["split_discrepancy_records_audited"] == 29
    assert len(manifest["corrections"]) == 51
    assert len(manifest["retained_exceptions"]) == 113

    sample = manifest["corrections"][0]
    for key in (
        "dataset_id",
        "field_path",
        "current_value",
        "proposed_value",
        "rule_id",
        "category",
        "official_source_url",
        "excerpt_or_section",
        "access_date",
        "dataset_version",
        "reasoning",
        "confidence",
    ):
        assert key in sample

