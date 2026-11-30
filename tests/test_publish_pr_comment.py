"""Security and functional regression tests for scripts/publish_pr_comment.py (Phase 5A)."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest

from scripts.publish_pr_comment import (
    MAX_ARTIFACT_BYTES,
    MAX_COMPRESSED_BYTES,
    STICKY_MARKER,
    AmbiguousPRAssociationError,
    ArtifactSecurityError,
    StaleWorkflowRunError,
    escape_untrusted_text,
    inspect_and_extract_artifact_zip,
    publish_sticky_pr_comment,
    render_trusted_pr_comment,
    validate_artifact_files,
)


def _base_report(head_sha: str = "abc123", pr_number: int | None = 10) -> dict:
    return {
        "schema_version": "1.0",
        "pr_number": pr_number,
        "base_sha": "base000",
        "head_sha": head_sha,
        "overall_status": "passed",
        "affected_dataset_ids": ["ds-one"],
        "validator_outcome": {"total_checked": 1, "fatal_errors": 0, "new_violations": 0, "baseline_violations": 0},
        "url_validation": {"checked_count": 1, "summary": {"reachable": 1}},
        "doi_validation": {"checked_count": 0, "summary": {}},
        "duplicate_screening": {"candidate_pairs_generated": 0, "comparisons_evaluated": 0, "matches_count": 0},
        "blocking_findings": [],
        "review_findings": [],
        "inconclusive_findings": [],
        "resource_usage": {"total_elapsed_ms": 50, "url_requests": 1, "doi_requests": 0, "duplicate_comparisons": 0},
    }


def _make_zip(entries: list[tuple[str, bytes, int | None]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data, mode in entries:
            zi = zipfile.ZipInfo(name)
            zi.compress_type = zipfile.ZIP_DEFLATED
            if mode is not None:
                zi.external_attr = mode << 16
            zf.writestr(zi, data)
    return buf.getvalue()


def test_escape_untrusted_text_and_trusted_template() -> None:
    raw = "## Fake Approved\n@everyone [phish](https://evil.test) ![img](x) <script>alert(1)</script> " + STICKY_MARKER
    escaped = escape_untrusted_text(raw)
    assert "<script>" not in escaped
    assert "@everyone" not in escaped
    assert "@\u200beveryone" in escaped
    assert "[" not in escaped
    assert "]" not in escaped
    assert STICKY_MARKER not in escaped

    rep = _base_report()
    rep["review_findings"] = [{"category": "note", "dataset_id": "ds-1", "message": raw}]
    rendered = render_trusted_pr_comment(rep, pr_number=10)
    assert rendered.startswith(STICKY_MARKER)
    assert "not** independent human scientific certification" in rendered
    assert "<script>" not in rendered
    assert "[phish]" not in rendered


def test_zip_pre_extraction_blocks_traversal_symlinks_bombs_and_unexpected(tmp_path: Path) -> None:
    # Path traversal
    z_trav = _make_zip([("../evil.json", b"{}", None)])
    with pytest.raises(ArtifactSecurityError, match="Path traversal"):
        inspect_and_extract_artifact_zip(z_trav, tmp_path / "t1")

    # Absolute path
    z_abs = _make_zip([("/etc/passwd", b"root", None)])
    with pytest.raises(ArtifactSecurityError, match="Path traversal"):
        inspect_and_extract_artifact_zip(z_abs, tmp_path / "t2")

    # Symlink entry (0o120777)
    z_sym = _make_zip([("pr-scientific-review.json", b"/etc/passwd", 0o120777)])
    with pytest.raises(ArtifactSecurityError, match="Symlink"):
        inspect_and_extract_artifact_zip(z_sym, tmp_path / "t3")

    # Unexpected file
    z_unexp = _make_zip([("run_me.sh", b"#!/bin/sh", None)])
    with pytest.raises(ArtifactSecurityError, match="Unexpected file"):
        inspect_and_extract_artifact_zip(z_unexp, tmp_path / "t4")

    # Duplicate entry
    z_dup = _make_zip([("pr-scientific-review.json", b"{}", None), ("pr-scientific-review.json", b"{}", None)])
    with pytest.raises(ArtifactSecurityError, match="Duplicate"):
        inspect_and_extract_artifact_zip(z_dup, tmp_path / "t5")

    # Compressed size limit
    with pytest.raises(ArtifactSecurityError, match="Compressed artifact size"):
        inspect_and_extract_artifact_zip(b"0" * (MAX_COMPRESSED_BYTES + 1), tmp_path / "t6")

    # Decompression bomb (small compressed size, huge uncompressed size)
    z_bomb = _make_zip([("pr-scientific-review.json", b"a" * (MAX_ARTIFACT_BYTES + 100), None)])
    assert len(z_bomb) < 50000
    (tmp_path / "t7").mkdir()
    with pytest.raises(ArtifactSecurityError, match="uncompressed size limit"):
        inspect_and_extract_artifact_zip(z_bomb, tmp_path / "t7")


def test_rejects_malformed_schema_and_forged_identities(tmp_path: Path) -> None:
    d1 = tmp_path / "a1"
    d1.mkdir()
    (d1 / "pr-scientific-review.json").write_text(json.dumps({"schema_version": "2.0"}))
    with pytest.raises(ArtifactSecurityError, match="missing required fields"):
        validate_artifact_files(d1, "VisionX25/OpenDatasets", 10, "abc123")

    # Forged workflow path (matching display name 'CI' but wrong workflow file)
    def api_bad_wf(method, url, token, payload):
        if url.endswith("/repos/VisionX25/OpenDatasets"):
            return 200, {"id": 1, "full_name": "VisionX25/OpenDatasets"}
        if "/actions/runs/" in url:
            return 200, {
                "id": 123,
                "name": "CI",
                "path": ".github/workflows/evil.yml",
                "event": "pull_request",
                "status": "completed",
                "head_sha": "abc123",
                "repository": {"id": 1, "full_name": "VisionX25/OpenDatasets"},
                "pull_requests": [{"number": 10}],
            }
        return 404, {}

    with pytest.raises(ArtifactSecurityError, match="workflow path"):
        publish_sticky_pr_comment("VisionX25/OpenDatasets", 123, "tok", expected_repo_id=1, api_fn=api_bad_wf)

    # Missing repo identity
    with pytest.raises(ArtifactSecurityError, match="repository identity"):
        publish_sticky_pr_comment("", 123, "tok", api_fn=api_bad_wf)


def test_fork_pr_resolution_stale_recheck_and_bot_ownership(tmp_path: Path) -> None:
    report_zip = _make_zip([("pr-scientific-review.json", json.dumps(_base_report("abc123", 10)).encode(), None)])
    calls: list[tuple[str, str]] = []

    def api_fork_ok(method, url, token, payload):
        calls.append((method, url))
        if url.endswith("/repos/VisionX25/OpenDatasets"):
            return 200, {"id": 42, "full_name": "VisionX25/OpenDatasets"}
        if "/actions/runs/123/artifacts" in url:
            return 200, {
                "artifacts": [
                    {
                        "name": "scientific-review-123",
                        "size_in_bytes": len(report_zip),
                        "expired": False,
                        "archive_download_url": "https://api.github.com/dl/1",
                    }
                ]
            }
        if "/actions/runs/123" in url:
            return 200, {
                "id": 123,
                "name": "CI",
                "path": ".github/workflows/ci.yml",
                "event": "pull_request",
                "status": "completed",
                "head_sha": "abc123",
                "repository": {"id": 42, "full_name": "VisionX25/OpenDatasets"},
                "pull_requests": [],  # Empty on fork PR!
            }
        if "/pulls?state=open" in url:
            return 200, [{"number": 10, "state": "open", "head": {"sha": "abc123"}}]
        if "/pulls/10" in url:
            return 200, {"number": 10, "state": "open", "head": {"sha": "abc123"}}
        if "/issues/10/comments" in url and method == "GET":
            return 200, [
                # Forged marker from non-bot or other bot must be ignored!
                {"id": 111, "body": f"{STICKY_MARKER}\nforged", "user": {"login": "attacker"}},
                {"id": 222, "body": f"{STICKY_MARKER}\nother-bot", "user": {"login": "other[bot]"}},
                {"id": 555, "body": f"{STICKY_MARKER}\nreal", "user": {"login": "github-actions[bot]"}},
            ]
        if "/issues/comments/555" in url and method == "PATCH":
            return 200, {"id": 555}
        return 404, {}

    res = publish_sticky_pr_comment(
        "VisionX25/OpenDatasets",
        123,
        "tok",
        expected_repo_id=42,
        api_fn=api_fork_ok,
        download_fn=lambda u, t, m: report_zip,
    )
    assert res == {"action": "updated", "comment_id": 555, "pr_number": 10, "head_sha": "abc123"}
    assert any(m == "PATCH" and "/comments/555" in u for m, u in calls)
    assert not any(m == "POST" for m, _ in calls)

    # Ambiguous PR association (0 matching open PRs)
    def api_ambig(method, url, token, payload):
        if "/pulls?state=open" in url:
            return 200, []
        return api_fork_ok(method, url, token, payload)

    with pytest.raises(AmbiguousPRAssociationError):
        publish_sticky_pr_comment("VisionX25/OpenDatasets", 123, "tok", expected_repo_id=42, api_fn=api_ambig)

    # Stale head detected on immediate pre-mutation recheck
    pull_calls = {"n": 0}

    def api_race_stale(method, url, token, payload):
        if "/pulls/10" in url:
            pull_calls["n"] += 1
            return 200, {"number": 10, "state": "open", "head": {"sha": "newhead" if pull_calls["n"] >= 1 else "abc123"}}
        return api_fork_ok(method, url, token, payload)

    with pytest.raises(StaleWorkflowRunError):
        publish_sticky_pr_comment(
            "VisionX25/OpenDatasets",
            123,
            "tok",
            expected_repo_id=42,
            api_fn=api_race_stale,
            download_fn=lambda u, t, m: report_zip,
        )
