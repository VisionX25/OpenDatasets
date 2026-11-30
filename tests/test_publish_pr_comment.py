"""Security and functional regression tests for scripts/publish_pr_comment.py."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.publish_pr_comment import (
    MAX_ARTIFACT_BYTES,
    STICKY_MARKER,
    ArtifactSecurityError,
    StaleWorkflowRunError,
    publish_sticky_pr_comment,
    sanitize_untrusted_markdown,
    validate_artifact_files,
)


def _write_artifact(dir_path: Path, report: dict, md: str = "## Review\nAll good.\n") -> None:
    dir_path.mkdir(parents=True, exist_ok=True)
    (dir_path / "pr-scientific-review.json").write_text(json.dumps(report), encoding="utf-8")
    (dir_path / "pr-scientific-review.md").write_text(md, encoding="utf-8")


def _base_report(head_sha: str = "abc123", pr_number: int | None = 10) -> dict:
    return {
        "schema_version": "1.0",
        "pr_number": pr_number,
        "base_sha": "base000",
        "head_sha": head_sha,
        "overall_status": "passed",
        "affected_dataset_ids": ["ds-one"],
    }


def test_sanitize_untrusted_markdown() -> None:
    raw = "Hello @everyone and @admin <script>alert(1)</script> " + STICKY_MARKER
    cleaned = sanitize_untrusted_markdown(raw)
    assert cleaned.startswith(STICKY_MARKER)
    assert "<script>" not in cleaned
    assert "@everyone" not in cleaned
    assert "@\u200beveryone" in cleaned
    assert cleaned.count(STICKY_MARKER) == 1


def test_rejects_forged_sha_pr_malformed_and_oversized(tmp_path: Path) -> None:
    # Forged head SHA
    d1 = tmp_path / "a1"
    _write_artifact(d1, _base_report(head_sha="evil999", pr_number=10))
    with pytest.raises(ArtifactSecurityError, match="head_sha"):
        validate_artifact_files(d1, "VisionX25/OpenDatasets", 10, "abc123")

    # Mismatched PR number
    d2 = tmp_path / "a2"
    _write_artifact(d2, _base_report(head_sha="abc123", pr_number=999))
    with pytest.raises(ArtifactSecurityError, match="pr_number"):
        validate_artifact_files(d2, "VisionX25/OpenDatasets", 10, "abc123")

    # Malformed JSON
    d3 = tmp_path / "a3"
    d3.mkdir()
    (d3 / "pr-scientific-review.json").write_text("{bad json")
    (d3 / "pr-scientific-review.md").write_text("hi")
    with pytest.raises(ArtifactSecurityError, match="Malformed JSON"):
        validate_artifact_files(d3, "VisionX25/OpenDatasets", 10, "abc123")

    # Oversized artifact
    d4 = tmp_path / "a4"
    _write_artifact(d4, _base_report(), md="x" * (MAX_ARTIFACT_BYTES + 100))
    with pytest.raises(ArtifactSecurityError, match="exceeds"):
        validate_artifact_files(d4, "VisionX25/OpenDatasets", 10, "abc123")


def test_stale_workflow_run_and_missing_pr_association(tmp_path: Path) -> None:
    art = tmp_path / "art"
    _write_artifact(art, _base_report(head_sha="oldsha", pr_number=10))

    def api_stale(method, url, token, payload):
        if "/actions/runs/" in url:
            return 200, {
                "name": "CI",
                "event": "pull_request",
                "head_sha": "oldsha",
                "repository": {"full_name": "VisionX25/OpenDatasets"},
                "pull_requests": [{"number": 10}],
            }
        if "/pulls/10" in url:
            return 200, {"head": {"sha": "newsha"}}
        return 404, {}

    with pytest.raises(StaleWorkflowRunError):
        publish_sticky_pr_comment("VisionX25/OpenDatasets", 123, art, "tok", api_fn=api_stale)

    def api_no_pr(method, url, token, payload):
        return 200, {
            "name": "CI",
            "event": "pull_request",
            "head_sha": "oldsha",
            "repository": {"full_name": "VisionX25/OpenDatasets"},
            "pull_requests": [],
        }

    with pytest.raises(ArtifactSecurityError, match="no associated pull request"):
        publish_sticky_pr_comment("VisionX25/OpenDatasets", 123, art, "tok", api_fn=api_no_pr)


def test_updates_existing_sticky_comment_instead_of_duplicating(tmp_path: Path) -> None:
    art = tmp_path / "art"
    _write_artifact(art, _base_report(head_sha="abc123", pr_number=10))
    calls: list[tuple[str, str]] = []

    def api_ok(method, url, token, payload):
        calls.append((method, url))
        if "/actions/runs/" in url:
            return 200, {
                "name": "CI",
                "event": "pull_request",
                "head_sha": "abc123",
                "repository": {"full_name": "VisionX25/OpenDatasets"},
                "pull_requests": [{"number": 10}],
            }
        if "/pulls/10" in url:
            return 200, {"head": {"sha": "abc123"}}
        if "/issues/10/comments" in url and method == "GET":
            return 200, [{"id": 555, "body": f"{STICKY_MARKER}\nOld body", "user": {"login": "github-actions[bot]", "type": "Bot"}}]
        if "/issues/comments/555" in url and method == "PATCH":
            return 200, {"id": 555}
        return 404, {}

    res = publish_sticky_pr_comment("VisionX25/OpenDatasets", 123, art, "tok", api_fn=api_ok)
    assert res["action"] == "updated"
    assert res["comment_id"] == 555
    assert any(m == "PATCH" for m, _ in calls)
    assert not any(m == "POST" for m, _ in calls)
