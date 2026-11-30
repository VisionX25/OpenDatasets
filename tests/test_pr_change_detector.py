"""Regression tests for scripts/pr_change_detector.py."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from scripts.pr_change_detector import GitHistoryError, detect_pr_dataset_changes


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _make_record(did: str, name: str, url: str = "https://example.org/ds", doi: str | None = None) -> dict:
    rec = {
        "schema_version": "1.0.0",
        "id": did,
        "slug": did,
        "name": name,
        "description": "A comprehensive benchmark dataset for machine learning evaluation.",
        "homepage_url": url,
        "publisher": {"name": "Test Lab", "type": "academic"},
        "modalities": ["nlp"],
        "tasks": ["text-classification"],
        "tags": ["benchmark"],
        "license": {"status": "verified_open", "name": "MIT", "spdx_id": "MIT", "commercial_use": "allowed"},
        "source_references": [{"title": "Repo", "url": url, "type": "repository"}],
        "verification": {"status": "verified"},
    }
    if doi:
        rec["citation"] = {"doi": doi, "paper_title": f"{name} Paper"}
    return rec


@pytest.fixture()
def temp_git_repo(tmp_path: Path) -> tuple[Path, str]:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Tester")
    _git(tmp_path, "config", "user.email", "tester@example.org")
    ds_dir = tmp_path / "data" / "datasets"
    ds_dir.mkdir(parents=True)
    (ds_dir / "ds-alpha.json").write_text(json.dumps(_make_record("ds-alpha", "Alpha Dataset"), indent=2) + "\n")
    (ds_dir / "ds-beta.json").write_text(json.dumps(_make_record("ds-beta", "Beta Dataset"), indent=2) + "\n")
    (ds_dir / "ds-gamma.json").write_text(json.dumps(_make_record("ds-gamma", "Gamma Dataset"), indent=2) + "\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    base_sha = _git(tmp_path, "rev-parse", "HEAD")
    return tmp_path, base_sha


def test_no_dataset_changes(temp_git_repo: tuple[Path, str]) -> None:
    repo, base_sha = temp_git_repo
    (repo / "README.md").write_text("docs update\n")
    _git(repo, "add", "README.md")
    _git(repo, "commit", "-m", "docs")
    head_sha = _git(repo, "rev-parse", "HEAD")

    report = detect_pr_dataset_changes(repo, base_sha, head_sha)
    assert report["has_dataset_changes"] is False
    assert report["counts"]["total_affected"] == 0
    assert report["added_or_changed_urls"] == []


def test_added_modified_deleted_and_renamed_records(temp_git_repo: tuple[Path, str]) -> None:
    repo, base_sha = temp_git_repo
    ds_dir = repo / "data" / "datasets"

    # Add (sufficiently distinct from ds-beta so git -M does not treat delete+add as rename)
    delta = {
        "schema_version": "1.0.0",
        "id": "ds-delta",
        "slug": "ds-delta",
        "name": "Completely Unrelated Geospatial Ocean Corpus",
        "description": (
            "Brand new distinct geospatial, bathymetric, and oceanographic sensor corpus "
            "collected across Pacific buoys and polar satellite altimetry missions from 2015 to 2025."
        ),
        "homepage_url": "https://oceanography-archive.org/pacific-altimetry",
        "publisher": {"name": "Ocean Institute", "type": "government"},
        "modalities": ["vision", "sensor", "time-series"],
        "tasks": ["climate-modeling", "anomaly-detection"],
        "tags": ["ocean", "satellite", "altimetry", "geospatial"],
        "license": {"status": "public_domain", "name": "CC0-1.0", "spdx_id": "CC0-1.0", "commercial_use": "allowed"},
        "source_references": [{"title": "Portal", "url": "https://oceanography-archive.org/pacific-altimetry", "type": "archive"}],
        "citation": {"doi": "10.1234/delta", "paper_title": "Pacific Altimetry Mission"},
        "verification": {"status": "verified"},
    }
    (ds_dir / "ds-delta.json").write_text(json.dumps(delta, indent=2) + "\n")
    # Modify URL & license
    alpha = _make_record("ds-alpha", "Alpha Dataset", "https://example.org/alpha-v2", "10.1234/alpha")
    alpha["license"]["commercial_use"] = "forbidden"
    (ds_dir / "ds-alpha.json").write_text(json.dumps(alpha, indent=2) + "\n")
    # Delete
    (ds_dir / "ds-beta.json").unlink()
    # Rename
    gamma = _make_record("ds-gamma-renamed", "Gamma Dataset")
    (ds_dir / "ds-gamma.json").unlink()
    (ds_dir / "ds-gamma-renamed.json").write_text(json.dumps(gamma, indent=2) + "\n")

    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", "changes")
    head_sha = _git(repo, "rev-parse", "HEAD")

    report = detect_pr_dataset_changes(repo, base_sha, head_sha)
    assert report["has_dataset_changes"] is True
    assert report["counts"]["added"] == 1
    assert report["counts"]["modified"] == 1
    assert report["counts"]["deleted"] == 1
    assert report["counts"]["renamed"] == 1
    assert set(report["affected_dataset_ids"]) == {"ds-alpha", "ds-beta", "ds-delta", "ds-gamma-renamed"}
    assert len(report["changed_dois"]) == 2
    assert any(u["url"] == "https://oceanography-archive.org/pacific-altimetry" for u in report["added_or_changed_urls"])
    assert any(u["url"] == "https://example.org/alpha-v2" for u in report["added_or_changed_urls"])


def test_formatting_only_change(temp_git_repo: tuple[Path, str]) -> None:
    repo, base_sha = temp_git_repo
    p = repo / "data" / "datasets" / "ds-alpha.json"
    p.write_text(p.read_text() + "\n\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "whitespace")
    head_sha = _git(repo, "rev-parse", "HEAD")

    report = detect_pr_dataset_changes(repo, base_sha, head_sha)
    assert report["has_dataset_changes"] is True
    assert report["dataset_diffs"][0]["categories"] == ["formatting_only"]
    assert report["dataset_diffs"][0]["field_changes"] == []


def test_missing_git_history_raises(temp_git_repo: tuple[Path, str]) -> None:
    repo, _ = temp_git_repo
    with pytest.raises(GitHistoryError):
        detect_pr_dataset_changes(repo, "deadbeef" * 5, "HEAD")


def test_main_advances_after_feature_branch_created(temp_git_repo: tuple[Path, str]) -> None:
    repo, ancestor_sha = temp_git_repo
    ds_dir = repo / "data" / "datasets"

    # Create feature branch from ancestor and modify ds-alpha
    _git(repo, "checkout", "-b", "feat/branch")
    alpha = _make_record("ds-alpha", "Alpha Feature Update")
    (ds_dir / "ds-alpha.json").write_text(json.dumps(alpha, indent=2) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat change")
    head_sha = _git(repo, "rev-parse", "HEAD")

    # Advance main independently by modifying ds-beta
    _git(repo, "checkout", "master" if "master" in _git(repo, "branch") else "main")
    beta = _make_record("ds-beta", "Beta Main Update")
    (ds_dir / "ds-beta.json").write_text(json.dumps(beta, indent=2) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main advance")
    advanced_main_sha = _git(repo, "rev-parse", "HEAD")

    # Diffing PR head against advanced main must ONLY report ds-alpha (using merge-base)
    report = detect_pr_dataset_changes(repo, advanced_main_sha, head_sha)
    assert report["effective_base_sha"] == ancestor_sha
    assert report["affected_dataset_ids"] == ["ds-alpha"]
