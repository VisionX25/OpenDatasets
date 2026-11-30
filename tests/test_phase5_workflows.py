"""Regression tests for Phase 5 workflow security boundaries and state reconciliation."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts.detect_metadata_drift import sync_drift_state_push

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_workflow_security_invariants() -> None:
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    pr_comment_text = (REPO_ROOT / ".github" / "workflows" / "pr-review-comment.yml").read_text(encoding="utf-8")
    drift_text = (REPO_ROOT / ".github" / "workflows" / "metadata-drift-monitor.yml").read_text(encoding="utf-8")

    # Never use pull_request_target
    for text in (ci_text, pr_comment_text, drift_text):
        assert "pull_request_target" not in text

    # ci.yml: combined budget & strict exit-code validation
    assert "Enforce combined audit artifact budget" in ci_text
    assert "COMBINED_BYTES=$((AUDIT_BYTES + REV_BYTES))" in ci_text
    assert "grep -Eq '^[0-9]+$'" in ci_text
    assert 'if [ "$REV_OUTCOME" = "skipped" ]' in ci_text

    # pr-review-comment.yml: workflow path verification & per-PR serialized concurrency
    assert "github.event.workflow_run.path == '.github/workflows/ci.yml'" in pr_comment_text
    assert "pr-review-comment-${{ github.event.workflow_run.pull_requests[0].number || github.event.workflow_run.head_branch }}" in pr_comment_text
    assert "download-artifact" not in pr_comment_text  # Artifact validated before extraction in Python

    # metadata-drift-monitor.yml: default-branch guard & non-hidden artifact path
    assert "github.ref == format('refs/heads/{0}', github.event.repository.default_branch)" in drift_text
    assert "$RUNNER_TEMP/drift-reports/drift-state.json" in drift_text
    assert "30 4 * * *" in drift_text


def test_sync_drift_state_push_preserves_other_files_and_fails_on_push_conflict(tmp_path: Path) -> None:
    # Create bare remote repo with monitoring-state containing source-link state.json
    remote = tmp_path / "remote.git"
    subprocess.run(["git", "init", "--bare", str(remote)], check=True, capture_output=True)

    seed = tmp_path / "seed"
    subprocess.run(["git", "clone", str(remote), str(seed)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Bot"], cwd=seed, check=True)
    subprocess.run(["git", "config", "user.email", "bot@example.org"], cwd=seed, check=True)
    subprocess.run(["git", "checkout", "--orphan", "monitoring-state"], cwd=seed, check=True, capture_output=True)
    (seed / "state.json").write_text(json.dumps({"source_links": "preserve-me"}), encoding="utf-8")
    subprocess.run(["git", "add", "state.json"], cwd=seed, check=True)
    subprocess.run(["git", "commit", "-m", "seed state.json"], cwd=seed, check=True, capture_output=True)
    subprocess.run(["git", "push", "origin", "monitoring-state"], cwd=seed, check=True, capture_output=True)

    # Working clone pushes drift-state.json
    work = tmp_path / "work"
    subprocess.run(["git", "clone", str(remote), str(work)], check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Bot"], cwd=work, check=True)
    subprocess.run(["git", "config", "user.email", "bot@example.org"], cwd=work, check=True)
    drift_file = tmp_path / "drift-state.json"
    drift_file.write_text(json.dumps({"version": "1.0", "cursor_index": 3, "records": {}}), encoding="utf-8")

    assert sync_drift_state_push("monitoring-state", drift_file, work, max_retries=2) is True

    # Verify BOTH state.json and drift-state.json exist on remote monitoring-state
    ls_out = subprocess.check_output(
        ["git", "ls-tree", "--name-only", "monitoring-state"], cwd=remote, text=True
    ).splitlines()
    assert "state.json" in ls_out
    assert "drift-state.json" in ls_out

    # Simulate persistent push failure -> must raise RuntimeError explicitly
    drift_file.write_text(json.dumps({"version": "1.0", "cursor_index": 4, "records": {}}), encoding="utf-8")
    real_run = subprocess.run

    def fail_push(cmd, *args, **kwargs):
        if cmd[:2] == ["git", "push"]:
            return subprocess.CompletedProcess(cmd, 1, "", "non-fast-forward rejected")
        return real_run(cmd, *args, **kwargs)

    with patch("scripts.detect_metadata_drift.subprocess.run", side_effect=fail_push):
        with pytest.raises(RuntimeError, match="Failed to push drift-state.json"):
            sync_drift_state_push("monitoring-state", drift_file, work, max_retries=2)
