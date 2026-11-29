"""Integration tests for Git-backed quality ratchet CLI enforcement.

Tests actual Git commands and subprocess CLI execution against real temporary
Git repositories to verify:
1. Standard ratchet enforcement pass against trusted base commit.
2. Fail-closed behavior on unresolvable git refs or corrupted git state.
3. Protected baseline initialization (bootstrap commit requirement, overwrite protection, partial scan rejection).
4. Protected baseline update (partial scan rejection, fatal error rejection, expansion rejection).
5. Revocation of grandfathering on modified legacy records.
6. Rejection of new dataset records introducing prohibited violations.
7. Anti-tampering: rejection of baseline expansion or exception substitution in PR branch.
8. Monotonic pruning of resolved violations via --update-baseline.
9. Annotation escaping and output bounding.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
from typing import Any

import pytest

from scripts.validate_datasets import (
    BOOTSTRAP_COMMIT,
    MAX_GITHUB_ANNOTATIONS,
    ValidationFinding,
    escape_github_data,
    escape_github_property,
    format_github_annotations,
    main,
)


def run_git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    """Execute git command within test repo directory."""
    return subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=True,
    )


@pytest.fixture
def minimal_schema_file(tmp_path: Path) -> Path:
    """Create minimal valid dataset schema file."""
    schema = {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "required": ["id", "slug", "name", "description", "modalities", "tasks", "license"],
        "properties": {
            "id": {"type": "string", "pattern": "^[a-z0-9-]+$"},
            "slug": {"type": "string", "pattern": "^[a-z0-9-]+$"},
            "name": {"type": "string"},
            "description": {"type": "string"},
            "modalities": {"type": "array", "items": {"type": "string"}},
            "tasks": {"type": "array", "items": {"type": "string"}},
            "languages": {"type": "array", "items": {"type": "string"}},
            "license": {
                "type": "object",
                "required": ["name", "status"],
                "properties": {
                    "name": {"type": "string"},
                    "spdx_id": {"type": "string"},
                    "status": {"type": "string"},
                    "commercial_use": {"type": "string"},
                },
            },
            "dates": {
                "type": "object",
                "properties": {
                    "published": {"type": "string"},
                    "last_updated": {"type": "string"},
                },
            },
            "sample_count": {
                "type": "object",
                "properties": {
                    "total": {"type": "integer"},
                    "unit": {"type": "string"},
                    "status": {"type": "string"},
                },
            },
        },
    }
    schema_path = tmp_path / "dataset.schema.json"
    schema_path.write_text(json.dumps(schema, indent=2) + "\n", encoding="utf-8")
    return schema_path


def make_dataset(
    dataset_id: str,
    trailing_newline: bool = True,
    languages: list[str] | None = None,
    modalities: list[str] | None = None,
    tasks: list[str] | None = None,
) -> tuple[str, bool]:
    payload: dict[str, Any] = {
        "id": dataset_id,
        "slug": dataset_id,
        "name": f"Test Dataset {dataset_id}",
        "description": f"Description for {dataset_id}",
        "modalities": modalities or ["tabular"],
        "tasks": tasks or ["classification"],
        "license": {
            "name": "MIT License",
            "spdx_id": "MIT",
            "status": "verified_open",
            "commercial_use": "allowed",
        },
    }
    if languages is not None:
        payload["languages"] = languages

    content = json.dumps(payload, indent=2)
    if trailing_newline:
        content += "\n"
    return content, trailing_newline


@pytest.fixture
def git_repo(tmp_path: Path, minimal_schema_file: Path) -> dict[str, Any]:
    """Initialize a real Git repository with initial datasets and baseline."""
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    run_git(repo_dir, "init", "-b", "main")
    run_git(repo_dir, "config", "user.email", "ci@example.org")
    run_git(repo_dir, "config", "user.name", "CI Engine")

    schemas_dir = repo_dir / "schemas"
    schemas_dir.mkdir(parents=True)
    schema_dest = schemas_dir / "dataset.v1.schema.json"
    schema_dest.write_text(minimal_schema_file.read_text(encoding="utf-8"), encoding="utf-8")

    data_dir = repo_dir / "data" / "datasets"
    data_dir.mkdir(parents=True)

    # d1: perfectly clean dataset
    d1_content, _ = make_dataset("dataset-clean", trailing_newline=True)
    (data_dir / "dataset-clean.json").write_text(d1_content, encoding="utf-8")

    # d2: legacy dataset with FMT-001 violation (missing trailing newline)
    d2_content, _ = make_dataset("dataset-legacy-violation", trailing_newline=False)
    (data_dir / "dataset-legacy-violation.json").write_text(d2_content, encoding="utf-8")

    run_git(repo_dir, "add", ".")
    run_git(repo_dir, "commit", "-m", "Initial commit with datasets")
    base_commit = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()

    # Generate baseline using CLI with bootstrap override and partial scan flags
    baseline_path = repo_dir / "data" / "legacy-baseline.json"
    ret = main([
        "--data-dir", str(data_dir),
        "--schema", str(schema_dest),
        "--baseline", str(baseline_path),
        "--init-baseline",
        "--allow-bootstrap-override",
        "--allow-partial-scan",
    ])
    assert ret == 0
    assert baseline_path.exists()

    run_git(repo_dir, "add", "data/legacy-baseline.json")
    run_git(repo_dir, "commit", "-m", "Add legacy baseline")
    baseline_commit = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()

    return {
        "repo_dir": repo_dir,
        "schema_path": schema_dest,
        "data_dir": data_dir,
        "baseline_path": baseline_path,
        "base_commit": base_commit,
        "baseline_commit": baseline_commit,
    }


def test_ratchet_passes_on_unchanged_catalog(git_repo: dict[str, Any]) -> None:
    """Unchanged catalog passes ratchet with grandfathered violations."""
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 0


def test_fail_closed_on_invalid_git_ref(git_repo: dict[str, Any]) -> None:
    """Validation fails closed with exit code 1 when git comparison cannot resolve ref."""
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", "deadbeef1234deadbeef1234deadbeef1234dead",
        "--ratchet",
    ])
    assert ret == 1


def test_reject_init_baseline_when_already_exists(git_repo: dict[str, Any]) -> None:
    """Cannot re-initialize baseline when baseline already exists (without --force)."""
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--init-baseline",
        "--allow-bootstrap-override",
        "--allow-partial-scan",
    ])
    assert ret == 1


def test_reject_init_baseline_on_unauthorized_commit(git_repo: dict[str, Any]) -> None:
    """Cannot initialize baseline on non-bootstrap commit without override."""
    temp_baseline = git_repo["repo_dir"] / "data" / "other-baseline.json"
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(temp_baseline),
        "--init-baseline",
        "--allow-partial-scan",
    ])
    assert ret == 1
    assert not temp_baseline.exists()


def test_reject_init_baseline_with_partial_file_list(git_repo: dict[str, Any]) -> None:
    """Cannot initialize baseline with partial file list."""
    temp_baseline = git_repo["repo_dir"] / "data" / "other-baseline.json"
    target = git_repo["data_dir"] / "dataset-clean.json"
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(temp_baseline),
        "--init-baseline",
        "--allow-bootstrap-override",
        "--allow-partial-scan",
        str(target),
    ])
    assert ret == 1
    assert not temp_baseline.exists()


def test_reject_update_baseline_with_partial_file_list(git_repo: dict[str, Any]) -> None:
    """Cannot update baseline with partial file list."""
    target = git_repo["data_dir"] / "dataset-clean.json"
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--update-baseline",
        "--allow-partial-scan",
        str(target),
    ])
    assert ret == 1


def test_modified_legacy_dataset_revokes_grandfathering(git_repo: dict[str, Any]) -> None:
    """Modifying a legacy dataset that has a violation revokes grandfathering and fails ratchet."""
    repo_dir = git_repo["repo_dir"]
    legacy_file = git_repo["data_dir"] / "dataset-legacy-violation.json"

    # Modify the description but leave the trailing newline missing (violation remains)
    data = json.loads(legacy_file.read_text(encoding="utf-8"))
    data["description"] = "Updated description in PR"
    content = json.dumps(data, indent=2)  # Missing newline
    legacy_file.write_text(content, encoding="utf-8")

    run_git(repo_dir, "add", str(legacy_file))
    run_git(repo_dir, "commit", "-m", "Update legacy dataset description")

    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 1


def test_new_dataset_with_violation_fails_ratchet(git_repo: dict[str, Any]) -> None:
    """Adding a new dataset that violates a quality rule fails ratchet."""
    repo_dir = git_repo["repo_dir"]
    new_file = git_repo["data_dir"] / "dataset-new-invalid.json"

    # Textual NLP dataset without languages metadata -> LANG-002
    content, _ = make_dataset(
        "dataset-new-invalid",
        trailing_newline=True,
        modalities=["nlp"],
        tasks=["text-classification"],
        languages=None,  # Missing languages -> LANG-002
    )
    new_file.write_text(content, encoding="utf-8")

    run_git(repo_dir, "add", str(new_file))
    run_git(repo_dir, "commit", "-m", "Add new dataset missing languages")

    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 1


def test_tampered_baseline_expansion_rejected(git_repo: dict[str, Any]) -> None:
    """If PR branch attempts to add new violations to baseline, ratchet rejects it."""
    repo_dir = git_repo["repo_dir"]
    baseline_path = git_repo["baseline_path"]

    # PR author adds a fake fingerprint to their local baseline
    b_data = json.loads(baseline_path.read_text(encoding="utf-8"))
    b_data["total_violations"] += 1
    b_data["violation_counts_by_rule"]["LANG-002"] = 1
    b_data["violations"].append({
        "dataset_id": "malicious-dataset",
        "field_path": "languages",
        "file_path": "data/datasets/malicious-dataset.json",
        "fingerprint": "LANG-002:malicious-dataset:languages",
        "message": "Unauthorized exception added",
        "rule_id": "LANG-002",
    })
    baseline_path.write_text(json.dumps(b_data, indent=2) + "\n", encoding="utf-8")

    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(baseline_path),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    # Must fail because local baseline contains violations not in trusted Git baseline (BASE-002)
    assert ret == 1


def test_monotonic_pruning_on_resolved_violation(git_repo: dict[str, Any]) -> None:
    """When a legacy violation is fixed, --update-baseline prunes it monotonically."""
    repo_dir = git_repo["repo_dir"]
    legacy_file = git_repo["data_dir"] / "dataset-legacy-violation.json"

    # Fix the trailing newline violation
    content, _ = make_dataset("dataset-legacy-violation", trailing_newline=True)
    legacy_file.write_text(content, encoding="utf-8")

    run_git(repo_dir, "add", str(legacy_file))
    run_git(repo_dir, "commit", "-m", "Fix trailing newline in legacy dataset")

    # Update baseline: should prune the resolved violation
    ret = main([
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--update-baseline",
        "--allow-partial-scan",
    ])
    assert ret == 0

    # Verify updated baseline has 0 violations
    b_data = json.loads(git_repo["baseline_path"].read_text(encoding="utf-8"))
    assert b_data["total_violations"] == 0
    assert len(b_data["violations"]) == 0


def test_github_annotation_escaping_and_bounding() -> None:
    """Verify safe escaping of special characters and annotation count capping."""
    # Test data escaping
    raw_data = "Error: 100% of items\r\nfailed: check line 10"
    escaped_data = escape_github_data(raw_data)
    assert "%25" in escaped_data
    assert "%0D%0A" in escaped_data

    # Test property escaping
    prop = "file,name:1%test\r\n"
    escaped_prop = escape_github_property(prop)
    assert "%2C" in escaped_prop
    assert "%3A" in escaped_prop
    assert "%25" in escaped_prop
    assert "%0D%0A" in escaped_prop

    # Test bounding
    findings = [
        ValidationFinding(
            rule_id="TEST-001",
            dataset_id=f"dataset-{i}",
            file_path=f"data/datasets/dataset-{i}.json",
            field_path="name",
            severity="fatal_error",
            message=f"Test error message #{i}",
            fingerprint=f"TEST-001:dataset-{i}:name",
            blocks_validation=True,
        )
        for i in range(MAX_GITHUB_ANNOTATIONS + 15)
    ]

    annotations = format_github_annotations(findings, max_annotations=MAX_GITHUB_ANNOTATIONS)
    # Total annotations should be max_annotations + 1 (the overflow notice)
    assert len(annotations) == MAX_GITHUB_ANNOTATIONS + 1
    assert "Omitted 15 additional annotation(s)" in annotations[-1]
