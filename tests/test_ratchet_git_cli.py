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
10. Required regression test cases:
    - Deleted proposed baseline (BASE-001)
    - Malformed proposed baseline (BASE-001)
    - Baseline containing stale exceptions (BASE-003)
    - Removed exception with active violation (BASE-004)
    - Bootstrap containing an invented exception (BOOT-002)
    - Bootstrap containing modified dataset files (BOOT-001)
    - Baseline update without trusted historical authority
    - Exact changed-file path matching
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
    GitError,
    ValidationFinding,
    escape_github_data,
    escape_github_property,
    format_github_annotations,
    load_trusted_baseline_from_git,
    main,
    resolve_target_bootstrap,
    validate_all_datasets,
    write_baseline_file,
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

    # Create baseline directly matching active violations
    baseline_path = repo_dir / "data" / "legacy-baseline.json"
    fp = "FMT-001:dataset-legacy-violation:formatting.trailing_newline"
    base_data = {
        "schema_version": "1.0",
        "generated_at_commit": base_commit,
        "bootstrap_commit": BOOTSTRAP_COMMIT,
        "total_violations": 1,
        "violation_counts_by_rule": {"FMT-001": 1},
        "violations": [
            {
                "fingerprint": fp,
                "rule_id": "FMT-001",
                "dataset_id": "dataset-legacy-violation",
                "file_path": "data/datasets/dataset-legacy-violation.json",
                "field_path": "formatting.trailing_newline",
                "message": "Missing trailing newline",
            }
        ],
    }
    write_baseline_file(baseline_path, base_data)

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
        "--repo-root", str(git_repo["repo_dir"]),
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
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", "deadbeef1234deadbeef1234deadbeef1234dead",
        "--ratchet",
    ])
    assert ret == 1


def test_reject_init_baseline_when_already_exists(git_repo: dict[str, Any]) -> None:
    """Cannot re-initialize baseline when baseline already exists."""
    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--init-baseline",
    ], _test_bootstrap_commit=git_repo["base_commit"])
    assert ret == 1


def test_reject_init_baseline_on_unauthorized_commit(git_repo: dict[str, Any]) -> None:
    """Cannot initialize baseline on non-bootstrap commit."""
    temp_baseline = git_repo["repo_dir"] / "data" / "other-baseline.json"
    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(temp_baseline),
        "--init-baseline",
    ])
    assert ret == 1
    assert not temp_baseline.exists()


def test_reject_init_baseline_with_partial_file_list(git_repo: dict[str, Any]) -> None:
    """Cannot initialize baseline with partial file list."""
    temp_baseline = git_repo["repo_dir"] / "data" / "other-baseline.json"
    target = git_repo["data_dir"] / "dataset-clean.json"
    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(temp_baseline),
        "--init-baseline",
        str(target),
    ], _test_bootstrap_commit=git_repo["base_commit"])
    assert ret == 1
    assert not temp_baseline.exists()


def test_reject_update_baseline_with_partial_file_list(git_repo: dict[str, Any]) -> None:
    """Cannot update baseline with partial file list."""
    target = git_repo["data_dir"] / "dataset-clean.json"
    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--update-baseline",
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
        "--repo-root", str(git_repo["repo_dir"]),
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
        "--repo-root", str(git_repo["repo_dir"]),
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
        "--repo-root", str(git_repo["repo_dir"]),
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
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--update-baseline",
    ])
    assert ret == 0

    # Verify updated baseline has 0 violations
    b_data = json.loads(git_repo["baseline_path"].read_text(encoding="utf-8"))
    assert b_data["total_violations"] == 0
    assert len(b_data["violations"]) == 0


def test_github_annotation_escaping_and_bounding() -> None:
    """Verify safe escaping of special characters and annotation count capping."""
    raw_data = "Error: 100% of items\r\nfailed: check line 10"
    escaped_data = escape_github_data(raw_data)
    assert "%25" in escaped_data
    assert "%0D%0A" in escaped_data

    prop = "file,name:1%test\r\n"
    escaped_prop = escape_github_property(prop)
    assert "%2C" in escaped_prop
    assert "%3A" in escaped_prop
    assert "%25" in escaped_prop
    assert "%0D%0A" in escaped_prop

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
    assert len(annotations) == MAX_GITHUB_ANNOTATIONS + 1
    assert "Omitted 15 additional annotation(s)" in annotations[-1]


# ==============================================================================
# Required Regression Tests (Independent Review Phase 2 Invariants)
# ==============================================================================


def test_deleted_proposed_baseline_rejected(git_repo: dict[str, Any]) -> None:
    """When trusted ratchet is enabled, deleting the proposed baseline fails with BASE-001."""
    git_repo["baseline_path"].unlink()
    assert not git_repo["baseline_path"].exists()

    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["baseline_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
    )
    assert any(f.rule_id == "BASE-001" and "does not exist" in f.message for f in findings)
    assert metrics["blocking_findings"] >= 1

    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 1


@pytest.mark.parametrize(
    "bad_content, expected_snippet",
    [
        ("{malformed json", "malformed json"),
        ("null", "must be a json object"),
        ('{"schema_version": "2.0", "generated_at_commit": "abc", "total_violations": 0, "violation_counts_by_rule": {}, "violations": []}', "unsupported or missing 'schema_version'"),
        ('{"schema_version": "1.0", "generated_at_commit": "abc", "total_violations": 5, "violation_counts_by_rule": {}, "violations": []}', "total_violations"),
        ('{"schema_version": "1.0", "a": 1, "a": 2}', "duplicate json key"),
    ],
)
def test_malformed_proposed_baseline_rejected(git_repo: dict[str, Any], bad_content: str, expected_snippet: str) -> None:
    """Malformed proposed baseline is rejected with fatal BASE-001 finding."""
    git_repo["baseline_path"].write_text(bad_content, encoding="utf-8")

    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["baseline_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
    )
    assert any(f.rule_id == "BASE-001" and expected_snippet.lower() in f.message.lower() for f in findings)
    assert metrics["blocking_findings"] >= 1

    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 1


def test_baseline_containing_stale_exceptions_rejected(git_repo: dict[str, Any]) -> None:
    """When a violation is resolved in a dataset record but retained in proposed baseline, ratchet rejects with BASE-003."""
    legacy_file = git_repo["data_dir"] / "dataset-legacy-violation.json"
    # Fix the trailing newline violation in the dataset file
    content, _ = make_dataset("dataset-legacy-violation", trailing_newline=True)
    legacy_file.write_text(content, encoding="utf-8")

    # Working-tree legacy-baseline.json STILL contains the exception for FMT-001 (stale exception)
    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["baseline_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
    )
    assert any(f.rule_id == "BASE-003" and "stale or resolved exception" in f.message for f in findings)
    assert metrics["blocking_findings"] >= 1

    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 1


def test_removed_exception_with_active_violation_rejected(git_repo: dict[str, Any]) -> None:
    """Removing an exception from proposed baseline while corresponding violation remains active is rejected with BASE-004."""
    # dataset-legacy-violation.json still has the FMT-001 violation active
    # Proposed baseline removes the FMT-001 exception
    empty_baseline = {
        "schema_version": "1.0",
        "generated_at_commit": git_repo["baseline_commit"],
        "bootstrap_commit": BOOTSTRAP_COMMIT,
        "total_violations": 0,
        "violation_counts_by_rule": {},
        "violations": [],
    }
    write_baseline_file(git_repo["baseline_path"], empty_baseline)

    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["baseline_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
    )
    assert any(f.rule_id == "BASE-004" and "illegally removes" in f.message for f in findings)
    assert metrics["blocking_findings"] >= 1

    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["baseline_commit"],
        "--ratchet",
    ])
    assert ret == 1


def test_bootstrap_containing_invented_exception_rejected(git_repo: dict[str, Any]) -> None:
    """Bootstrap commit containing an invented exception not matching active findings is rejected with BOOT-002."""
    # At base_commit, data/legacy-baseline.json does not exist.
    invented_baseline = {
        "schema_version": "1.0",
        "generated_at_commit": git_repo["base_commit"],
        "bootstrap_commit": git_repo["base_commit"],
        "total_violations": 2,
        "violation_counts_by_rule": {"FMT-001": 1, "LANG-002": 1},
        "violations": [
            {
                "fingerprint": "FMT-001:dataset-legacy-violation:formatting.trailing_newline",
                "rule_id": "FMT-001",
                "dataset_id": "dataset-legacy-violation",
                "file_path": "data/datasets/dataset-legacy-violation.json",
                "field_path": "formatting.trailing_newline",
                "message": "Missing trailing newline",
            },
            {
                "fingerprint": "LANG-002:dataset-clean:languages",
                "rule_id": "LANG-002",
                "dataset_id": "dataset-clean",
                "file_path": "data/datasets/dataset-clean.json",
                "field_path": "languages",
                "message": "Invented language warning",
            },
        ],
    }
    write_baseline_file(git_repo["baseline_path"], invented_baseline)

    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["base_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
        test_bootstrap_commit=git_repo["base_commit"],
    )
    assert any(f.rule_id == "BOOT-002" and "Invented exceptions" in f.message for f in findings)
    assert metrics["blocking_findings"] >= 1

    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["base_commit"],
        "--ratchet",
    ], _test_bootstrap_commit=git_repo["base_commit"])
    assert ret == 1


def test_bootstrap_containing_modified_dataset_files_rejected(git_repo: dict[str, Any]) -> None:
    """Bootstrap commit with modified dataset files relative to bootstrap commit is rejected with BOOT-001."""
    # Modify dataset-clean.json relative to base_commit
    clean_file = git_repo["data_dir"] / "dataset-clean.json"
    d_clean = json.loads(clean_file.read_text(encoding="utf-8"))
    d_clean["description"] = "Modified description during bootstrap"
    clean_file.write_text(json.dumps(d_clean, indent=2) + "\n", encoding="utf-8")

    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["base_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
        test_bootstrap_commit=git_repo["base_commit"],
    )
    assert any(f.rule_id == "BOOT-001" and "modified/added/deleted files" in f.message for f in findings)
    assert metrics["blocking_findings"] >= 1

    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--trusted-base", git_repo["base_commit"],
        "--ratchet",
    ], _test_bootstrap_commit=git_repo["base_commit"])
    assert ret == 1


def test_baseline_update_without_trusted_authority_rejected(git_repo: dict[str, Any], capsys: pytest.CaptureFixture[str]) -> None:
    """--update-baseline without --trusted-base fails with exit code 1 and descriptive error."""
    ret = main([
        "--repo-root", str(git_repo["repo_dir"]),
        "--data-dir", str(git_repo["data_dir"]),
        "--schema", str(git_repo["schema_path"]),
        "--baseline", str(git_repo["baseline_path"]),
        "--update-baseline",
    ])
    assert ret == 1
    captured = capsys.readouterr()
    assert "--update-baseline requires --trusted-base" in captured.err


def test_exact_changed_file_path_matching(tmp_path: Path, minimal_schema_file: Path) -> None:
    """Path matching uses exact normalized repository-relative paths, preventing false grandfathering revocation."""
    repo_dir = tmp_path / "exact_match_repo"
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

    # Two datasets where one's filename has a common substring:
    # 1. "alpha.json"
    # 2. "sub-alpha.json"
    c1, _ = make_dataset("alpha", trailing_newline=False)
    c2, _ = make_dataset("sub-alpha", trailing_newline=False)
    (data_dir / "alpha.json").write_text(c1, encoding="utf-8")
    (data_dir / "sub-alpha.json").write_text(c2, encoding="utf-8")

    run_git(repo_dir, "add", ".")
    run_git(repo_dir, "commit", "-m", "Commit datasets")
    base_commit = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()

    baseline_path = repo_dir / "data" / "legacy-baseline.json"
    base_data = {
        "schema_version": "1.0",
        "generated_at_commit": base_commit,
        "bootstrap_commit": BOOTSTRAP_COMMIT,
        "total_violations": 2,
        "violation_counts_by_rule": {"FMT-001": 2},
        "violations": [
            {
                "fingerprint": "FMT-001:alpha:formatting.trailing_newline",
                "rule_id": "FMT-001",
                "dataset_id": "alpha",
                "file_path": "data/datasets/alpha.json",
                "field_path": "formatting.trailing_newline",
                "message": "Missing trailing newline",
            },
            {
                "fingerprint": "FMT-001:sub-alpha:formatting.trailing_newline",
                "rule_id": "FMT-001",
                "dataset_id": "sub-alpha",
                "file_path": "data/datasets/sub-alpha.json",
                "field_path": "formatting.trailing_newline",
                "message": "Missing trailing newline",
            },
        ],
    }
    write_baseline_file(baseline_path, base_data)
    run_git(repo_dir, "add", "data/legacy-baseline.json")
    run_git(repo_dir, "commit", "-m", "Commit baseline")
    baseline_commit = run_git(repo_dir, "rev-parse", "HEAD").stdout.strip()

    # Modify ONLY sub-alpha.json (fix description, keep trailing newline missing so violation is still active)
    data_sub = json.loads((data_dir / "sub-alpha.json").read_text(encoding="utf-8"))
    data_sub["description"] = "Updated sub-alpha description"
    (data_dir / "sub-alpha.json").write_text(json.dumps(data_sub, indent=2), encoding="utf-8")

    run_git(repo_dir, "add", "data/datasets/sub-alpha.json")
    run_git(repo_dir, "commit", "-m", "Update sub-alpha.json only")

    # In validate_all_datasets:
    # sub-alpha.json was changed -> grandfathering revoked -> fails ratchet
    # alpha.json was UNCHANGED -> grandfathering preserved -> FMT-001:alpha:formatting.trailing_newline is grandfathered!
    total, passed, findings, metrics = validate_all_datasets(
        data_dir=data_dir,
        schema_path=schema_dest,
        baseline_path=baseline_path,
        trusted_base=baseline_commit,
        ratchet=True,
        return_findings=True,
        repo_root=repo_dir,
    )
    # alpha.json is grandfathered (1 grandfathered violation)
    assert metrics["grandfathered_violations"] == 1
    # sub-alpha.json has grandfathering revoked (1 new/blocking violation)
    assert metrics["new_violations"] == 1
    assert metrics["blocking_findings"] == 1

    blocking_findings = [f for f in findings if f.blocks_validation]
    assert len(blocking_findings) == 1
    assert blocking_findings[0].dataset_id == "sub-alpha"

    # Also test rename handling:
    # Rename alpha.json -> renamed_alpha.json
    run_git(repo_dir, "mv", "data/datasets/alpha.json", "data/datasets/renamed_alpha.json")
    run_git(repo_dir, "commit", "-m", "Rename alpha.json")

    # Renamed file is detected as changed, so its grandfathering is revoked
    total_r, passed_r, findings_r, metrics_r = validate_all_datasets(
        data_dir=data_dir,
        schema_path=schema_dest,
        baseline_path=baseline_path,
        trusted_base=baseline_commit,
        ratchet=True,
        return_findings=True,
        repo_root=repo_dir,
    )
    # Both are now changed / blocking
    assert metrics_r["blocking_findings"] >= 2


def test_bootstrap_baseline_existence_nonzero_exit_raises_git_error(git_repo: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-zero git ls-tree exit code during bootstrap existence verification must raise GitError."""
    real_run = subprocess.run

    def mock_run(cmd: list[str] | Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and len(cmd) > 1 and cmd[0] == "git" and cmd[1] == "ls-tree":
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=128,
                stdout="",
                stderr="fatal: corrupt packfile",
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", mock_run)

    with pytest.raises(GitError, match="Failed to check baseline existence at bootstrap commit"):
        load_trusted_baseline_from_git(
            git_repo["repo_dir"],
            trusted_base=git_repo["base_commit"],
            test_bootstrap_commit=git_repo["base_commit"],
        )


def test_bootstrap_dataset_immutability_nonzero_diff_fails_validation(git_repo: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> None:
    """Non-zero git diff exit code during bootstrap verification must fail validation."""
    real_run = subprocess.run

    def mock_run(cmd: list[str] | Any, *args: Any, **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if isinstance(cmd, list) and len(cmd) > 1 and cmd[0] == "git" and cmd[1] == "diff":
            return subprocess.CompletedProcess(
                args=cmd,
                returncode=128,
                stdout="",
                stderr="fatal: unable to read tree object",
            )
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", mock_run)

    total, passed, findings, metrics = validate_all_datasets(
        data_dir=git_repo["data_dir"],
        schema_path=git_repo["schema_path"],
        baseline_path=git_repo["baseline_path"],
        trusted_base=git_repo["base_commit"],
        ratchet=True,
        return_findings=True,
        repo_root=git_repo["repo_dir"],
        test_bootstrap_commit=git_repo["base_commit"],
    )
    # Must fail closed with a fatal GIT-002 error
    assert metrics["blocking_findings"] >= 1
    assert any(f.rule_id == "GIT-002" and "Failed to check dataset differences" in f.message for f in findings)


def test_env_bootstrap_override_isolated_from_production(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """_OPENDATASETS_TEST_BOOTSTRAP_COMMIT must be isolated from production and normal execution."""
    from scripts.validate_datasets import REPO_ROOT

    fake_commit = "deadbeef1234deadbeef1234deadbeef1234dead"
    monkeypatch.setenv("_OPENDATASETS_TEST_BOOTSTRAP_COMMIT", fake_commit)

    # 1. On production repository, testing env override is unconditionally rejected
    assert resolve_target_bootstrap(REPO_ROOT) == BOOTSTRAP_COMMIT

    # 2. In normal CLI execution (PYTEST_CURRENT_TEST absent), env override is rejected
    monkeypatch.delenv("PYTEST_CURRENT_TEST", raising=False)
    temp_repo = tmp_path / "temp_repo"
    temp_repo.mkdir()
    assert resolve_target_bootstrap(temp_repo) == BOOTSTRAP_COMMIT

    # 3. In CI execution without test runner (GITHUB_ACTIONS=true, PYTEST_CURRENT_TEST absent)
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    assert resolve_target_bootstrap(temp_repo) == BOOTSTRAP_COMMIT

    # 4. Inside test runner on non-production repo, env override is honored
    monkeypatch.setenv("PYTEST_CURRENT_TEST", "tests/test_ratchet_git_cli.py::dummy_test")
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    assert resolve_target_bootstrap(temp_repo) == fake_commit

