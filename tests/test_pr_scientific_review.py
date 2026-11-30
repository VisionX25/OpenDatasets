"""Regression tests for scripts/pr_scientific_review.py."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

from scripts.pr_scientific_review import REPO_ROOT, render_markdown_report, run_scientific_premerge_review


def _git(repo: Path, *args: str) -> str:
    res = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, check=True)
    return res.stdout.strip()


def _make_valid_record(did: str, url: str = "https://example.org/ds", doi: str | None = None) -> dict:
    rec = {
        "schema_version": "1.0.0",
        "id": did,
        "slug": did,
        "name": f"Dataset {did}",
        "description": "A scientifically curated benchmark dataset for machine learning.",
        "homepage_url": url,
        "publisher": {"name": "Research Lab", "type": "academic"},
        "modalities": ["nlp"],
        "tasks": ["text-classification"],
        "tags": ["nlp"],
        "languages": ["en"],
        "license": {"status": "verified_open", "name": "MIT", "spdx_id": "MIT", "commercial_use": "allowed"},
        "sample_count": {"total": 1000, "unit": "examples", "status": "verified"},
        "source_references": [{"title": "Homepage", "url": url, "type": "official_website"}],
        "verification": {"status": "verified"},
    }
    if doi:
        rec["citation"] = {"doi": doi, "paper_title": f"Paper for {did}"}
    return rec


def _init_mini_repo(tmp_path: Path) -> tuple[Path, str]:
    _git(tmp_path, "init")
    _git(tmp_path, "config", "user.name", "Tester")
    _git(tmp_path, "config", "user.email", "tester@example.org")
    (tmp_path / "schemas").mkdir()
    shutil.copy(REPO_ROOT / "schemas" / "dataset.v1.schema.json", tmp_path / "schemas" / "dataset.v1.schema.json")
    (tmp_path / "data" / "datasets").mkdir(parents=True)
    (tmp_path / "data" / "legacy-baseline.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "generated_at_commit": "0" * 40,
                "total_violations": 0,
                "violation_counts_by_rule": {},
                "violations": [],
            },
            indent=2,
        )
        + "\n"
    )
    (tmp_path / "data" / "datasets" / "ds-one.json").write_text(
        json.dumps(_make_valid_record("ds-one"), indent=2) + "\n"
    )
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    return tmp_path, _git(tmp_path, "rev-parse", "HEAD")


def test_review_blocks_unsafe_url_and_bad_doi_syntax(tmp_path: Path) -> None:
    repo, base_sha = _init_mini_repo(tmp_path)
    bad = _make_valid_record("ds-bad", url="http://169.254.169.254/latest/meta-data/", doi="not-a-doi")
    (repo / "data" / "datasets" / "ds-bad.json").write_text(json.dumps(bad, indent=2) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add bad")
    head_sha = _git(repo, "rev-parse", "HEAD")

    report = run_scientific_premerge_review(repo, base_sha=base_sha, head_sha=head_sha, pr_number=42)
    assert report["overall_status"] == "blocked"
    cats = {f["category"] for f in report["blocking_findings"]}
    assert "unsafe_url" in cats
    assert "invalid_doi_syntax" in cats

    md = render_markdown_report(report)
    assert "BLOCKED" in md
    assert "#42" in md


def test_review_does_not_block_on_skip_network_clean_addition(tmp_path: Path) -> None:
    repo, base_sha = _init_mini_repo(tmp_path)
    good = _make_valid_record("ds-two", url="https://example.org/two")
    (repo / "data" / "datasets" / "ds-two.json").write_text(json.dumps(good, indent=2) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "add two")
    head_sha = _git(repo, "rev-parse", "HEAD")

    report = run_scientific_premerge_review(repo, base_sha=base_sha, head_sha=head_sha, skip_network=True)
    assert report["blocking_findings"] == []
    assert report["overall_status"] == "passed"
    assert report["affected_dataset_ids"] == ["ds-two"]


def test_evaluated_merge_catalog_detects_duplicate_added_on_main_after_branch(tmp_path: Path) -> None:
    repo, ancestor_sha = _init_mini_repo(tmp_path)

    # Feature branch adds feat-dup
    _git(repo, "checkout", "-b", "feat/dup-test")
    feat_rec = _make_valid_record("feat-dup", url="https://example.org/feat-dup")
    feat_rec["name"] = "Abcdefghij Benchmark"
    (repo / "data" / "datasets" / "feat-dup.json").write_text(json.dumps(feat_rec, indent=2) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "feat adds feat-dup")
    head_sha = _git(repo, "rev-parse", "HEAD")

    # Main advances after feature branch creation, adding main-added (fuzzy duplicate of feat-dup)
    _git(repo, "checkout", "master" if "master" in _git(repo, "branch") else "main")
    main_rec = _make_valid_record("main-added", url="https://example.org/main-added")
    main_rec["name"] = "Xbcdefghij Benchmark"
    (repo / "data" / "datasets" / "main-added.json").write_text(json.dumps(main_rec, indent=2) + "\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "main adds main-added")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Simulate GitHub pull_request merge commit
    _git(repo, "checkout", "-b", "pr-merge", base_sha)
    _git(repo, "merge", "--no-ff", head_sha, "-m", "Merge PR into main")
    merge_sha = _git(repo, "rev-parse", "HEAD")

    report = run_scientific_premerge_review(
        repo,
        base_sha=base_sha,
        head_sha=head_sha,
        evaluated_merge_sha=merge_sha,
        pr_number=77,
        skip_network=True,
    )
    # Contribution diff must ONLY include feat-dup (not main-added!)
    assert report["affected_dataset_ids"] == ["feat-dup"]
    assert report["merge_base_sha"] == ancestor_sha
    assert report["evaluated_merge_sha"] == merge_sha
    # Duplicate screening against evaluated_merge_sha MUST detect feat-dup <-> main-added
    assert report["duplicate_screening"]["matches_count"] >= 1
    pair_ids = {m["pair_id"] for m in report["duplicate_screening"]["matches"]}
    assert "feat-dup__main-added" in pair_ids

    # Invalid merge SHA (not descending from base_sha) must fail conservatively
    bad_report = run_scientific_premerge_review(
        repo,
        base_sha=base_sha,
        head_sha=head_sha,
        evaluated_merge_sha=head_sha,  # head_sha does not descend from advanced base_sha
        pr_number=77,
        skip_network=True,
    )
    assert bad_report["overall_status"] == "blocked"
    assert any(f["category"] == "missing_git_history" for f in bad_report["blocking_findings"])
