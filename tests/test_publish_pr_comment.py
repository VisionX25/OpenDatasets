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


def _base_report(
    head_sha: str = "abc123",
    pr_number: int | None = 10,
    base_sha: str = "base000",
    evaluated_merge_sha: str = "merge123",
    run_id: int | None = 123,
    run_attempt: int | None = 1,
) -> dict:
    return {
        "schema_version": "1.0",
        "pr_number": pr_number,
        "run_id": run_id,
        "run_attempt": run_attempt,
        "base_sha": base_sha,
        "head_sha": head_sha,
        "evaluated_merge_sha": evaluated_merge_sha,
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
    rep["overall_status"] = "needs_review"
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
                        "id": 9001,
                        "name": "scientific-review-123",
                        "size_in_bytes": len(report_zip),
                        "expired": False,
                        "workflow_run": {"id": 123},
                        "archive_download_url": "https://api.github.com/dl/1",
                    }
                ]
            }
        if "/actions/runs/123" in url:
            return 200, {
                "id": 123,
                "run_attempt": 1,
                "name": "CI",
                "path": ".github/workflows/ci.yml",
                "event": "pull_request",
                "status": "completed",
                "head_sha": "abc123",
                "repository": {"id": 42, "full_name": "VisionX25/OpenDatasets"},
                "pull_requests": [],  # Empty on fork PR!
            }
        if "/pulls?state=open" in url:
            return 200, [
                {
                    "number": 10,
                    "state": "open",
                    "merge_commit_sha": "merge123",
                    "head": {"sha": "abc123", "ref": "feat/fork", "repo": {"full_name": "fork/OpenDatasets"}},
                    "base": {"sha": "base000", "ref": "main", "repo": {"full_name": "VisionX25/OpenDatasets"}},
                }
            ]
        if "/pulls/10" in url:
            return 200, {
                "number": 10,
                "state": "open",
                "merge_commit_sha": "merge123",
                "head": {"sha": "abc123", "ref": "feat/fork", "repo": {"full_name": "fork/OpenDatasets"}},
                "base": {"sha": "base000", "ref": "main", "repo": {"full_name": "VisionX25/OpenDatasets"}},
            }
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
            return 200, {
                "number": 10,
                "state": "open",
                "merge_commit_sha": "merge123",
                "head": {
                    "sha": "newhead" if pull_calls["n"] >= 1 else "abc123",
                    "ref": "feat/fork",
                    "repo": {"full_name": "fork/OpenDatasets"},
                },
                "base": {"sha": "base000", "ref": "main", "repo": {"full_name": "VisionX25/OpenDatasets"}},
            }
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


def test_download_strips_auth_on_cross_origin_redirect_and_rejects_evil_host() -> None:
    import socket
    from unittest.mock import patch

    from scripts.publish_pr_comment import _default_download_bytes

    seen_headers: list[tuple[str, str | None]] = []

    class _Resp:
        def __init__(self, status: int, body: bytes = b"", headers: dict | None = None):
            self.status = status
            self._buf = io.BytesIO(body)
            self.headers = headers or {}

        def getcode(self) -> int:
            return self.status

        def read(self, n: int = -1) -> bytes:
            return self._buf.read(n)

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

    class _Opener:
        def __init__(self, target_redirect: str):
            self.target_redirect = target_redirect

        def open(self, req, timeout=20):
            import urllib.parse

            seen_headers.append((req.full_url, req.get_header("Authorization")))
            if urllib.parse.urlparse(req.full_url).hostname == "api.github.com":
                return _Resp(302, headers={"Location": self.target_redirect})
            return _Resp(200, b"ZIPDATA")

    with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]):
        data = _default_download_bytes(
            "https://api.github.com/repos/VisionX25/OpenDatasets/actions/artifacts/1/zip",
            token="secret-gh-token",
            opener=_Opener("https://objects.githubusercontent.com/signed?sig=abc"),
        )
    assert data == b"ZIPDATA"
    assert seen_headers[0][1] == "Bearer secret-gh-token"
    assert seen_headers[1][1] is None  # Authorization MUST NOT be sent to storage redirect!

    # Reject redirect to untrusted domain
    with patch("socket.getaddrinfo", return_value=[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]):
        with pytest.raises(ArtifactSecurityError, match="Unexpected redirect host"):
            _default_download_bytes(
                "https://api.github.com/repos/VisionX25/OpenDatasets/actions/artifacts/1/zip",
                token="secret-gh-token",
                opener=_Opener("https://evil.example.com/steal"),
            )


def test_contradictory_report_and_stale_base_and_older_run_rejected() -> None:
    from scripts.publish_pr_comment import validate_report_schema

    bad_status = _base_report()
    bad_status["blocking_findings"] = [{"category": "unsafe_url", "message": "bad"}]
    bad_status["overall_status"] = "passed"
    with pytest.raises(ArtifactSecurityError, match="Contradictory report"):
        validate_report_schema(bad_status, trusted_pr_number=10, trusted_head_sha="abc123", trusted_base_sha="base000")

    # Mismatched trusted_base_sha rejected
    with pytest.raises(ArtifactSecurityError, match="base_sha"):
        validate_report_schema(_base_report(base_sha="oldbase"), trusted_pr_number=10, trusted_head_sha="abc123", trusted_base_sha="newbase")

    # Older run_id cannot overwrite newer run_id persisted in sticky comment meta
    from scripts.publish_pr_comment import _check_existing_comment_freshness

    newer_body = f'{STICKY_MARKER}\n<!-- opendatasets-review-meta:{{"run_id":200,"run_attempt":1}} -->\n'
    with pytest.raises(StaleWorkflowRunError, match="newer run 200"):
        _check_existing_comment_freshness(newer_body, run_id=199, run_attempt=1)


def _measure_json_depth(obj: object, depth: int = 0) -> int:
    if isinstance(obj, dict):
        return max([depth] + [_measure_json_depth(v, depth + 1) for v in obj.values()])
    if isinstance(obj, list):
        return max([depth] + [_measure_json_depth(v, depth + 1) for v in obj])
    return depth


def test_producer_consumer_integration_with_nested_reports_and_depth_boundary(tmp_path: Path) -> None:
    import shutil
    import subprocess

    from scripts.pr_scientific_review import REPO_ROOT, run_scientific_premerge_review
    from scripts.publish_pr_comment import MAX_JSON_DEPTH, validate_report_schema

    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Tester"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "tester@example.org"], cwd=repo, check=True)
    (repo / "schemas").mkdir()
    shutil.copy(REPO_ROOT / "schemas" / "dataset.v1.schema.json", repo / "schemas" / "dataset.v1.schema.json")
    (repo / "data" / "datasets").mkdir(parents=True)
    (repo / "data" / "legacy-baseline.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "generated_at_commit": "0" * 40,
                "total_violations": 0,
                "violation_counts_by_rule": {},
                "violations": [],
            }
        )
        + "\n"
    )

    base_ds = {
        "schema_version": "1.0.0",
        "id": "ds-alpha",
        "slug": "ds-alpha",
        "name": "Alpha Benchmark",
        "description": "Initial description for the Alpha benchmark dataset.",
        "homepage_url": "https://example.org/alpha",
        "publisher": {"name": "Lab", "type": "academic"},
        "modalities": ["nlp"],
        "tasks": ["text-classification"],
        "tags": ["nlp"],
        "languages": ["en"],
        "license": {"status": "verified_open", "name": "MIT", "spdx_id": "MIT", "commercial_use": "allowed"},
        "sample_count": {
            "total": 100,
            "splits": {"train": 80, "test": 20},
            "unit": "examples",
            "status": "verified",
            "breakdown": [{"label": "tokens", "value": 5000, "unit": "tokens"}],
        },
        "source_references": [{"title": "Home", "url": "https://example.org/alpha", "type": "official_website"}],
        "verification": {"status": "verified"},
    }
    (repo / "data" / "datasets" / "ds-alpha.json").write_text(json.dumps(base_ds, indent=2) + "\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "base"], cwd=repo, check=True, capture_output=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    # Scenario 1: Modify ds-alpha (description, nested sample_count.breakdown, source_references) + add duplicate (review finding)
    mod_ds = json.loads(json.dumps(base_ds))
    mod_ds["description"] = "Updated scientific description for Alpha benchmark dataset."
    mod_ds["sample_count"]["breakdown"].append({"label": "documents", "value": 100, "unit": "docs"})
    mod_ds["source_references"].append({"title": "Docs", "url": "https://example.org/alpha/docs", "type": "documentation"})
    (repo / "data" / "datasets" / "ds-alpha.json").write_text(json.dumps(mod_ds, indent=2) + "\n")

    dup_ds = json.loads(json.dumps(base_ds))
    dup_ds["id"] = "ds-alpha-twin"
    dup_ds["slug"] = "ds-alpha-twin"
    dup_ds["name"] = "Alpha Benchmark Twin"
    (repo / "data" / "datasets" / "ds-alpha-twin.json").write_text(json.dumps(dup_ds, indent=2) + "\n")

    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "modify and add"], cwd=repo, check=True, capture_output=True)
    head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    rep = run_scientific_premerge_review(
        repo,
        base_sha=base_sha,
        head_sha=head_sha,
        evaluated_merge_sha=head_sha,
        pr_number=55,
        run_id=777,
        run_attempt=1,
        skip_network=True,
    )
    depth = _measure_json_depth(rep)
    assert 8 <= depth <= MAX_JSON_DEPTH
    assert rep["overall_status"] == "needs_review"

    # Pass real producer output through real consumer ZIP + schema + renderer
    art_zip = _make_zip([("pr-scientific-review.json", json.dumps(rep).encode("utf-8"), None)])
    posted_bodies: list[str] = []

    def api_real_flow(method, url, token, payload):
        if url.endswith("/repos/VisionX25/OpenDatasets"):
            return 200, {"id": 42, "full_name": "VisionX25/OpenDatasets"}
        if "/actions/runs/777/artifacts" in url:
            return 200, {
                "artifacts": [
                    {
                        "id": 1,
                        "name": "scientific-review-777",
                        "size_in_bytes": len(art_zip),
                        "expired": False,
                        "workflow_run": {"id": 777},
                        "archive_download_url": "https://api.github.com/dl/1",
                    }
                ]
            }
        if "/actions/runs/777" in url:
            return 200, {
                "id": 777,
                "run_attempt": 1,
                "name": "CI",
                "path": ".github/workflows/ci.yml",
                "event": "pull_request",
                "status": "completed",
                "head_sha": head_sha,
                "repository": {"id": 42, "full_name": "VisionX25/OpenDatasets"},
                "pull_requests": [{"number": 55}],
            }
        if "/pulls/55" in url:
            return 200, {
                "number": 55,
                "state": "open",
                "merge_commit_sha": head_sha,
                "head": {"sha": head_sha, "ref": "feat/x", "repo": {"full_name": "VisionX25/OpenDatasets"}},
                "base": {"sha": base_sha, "ref": "main", "repo": {"full_name": "VisionX25/OpenDatasets"}},
            }
        if "/issues/55/comments" in url and method == "GET":
            return 200, []
        if "/issues/55/comments" in url and method == "POST":
            posted_bodies.append(payload["body"])
            return 201, {"id": 888}
        return 404, {}

    pub_res = publish_sticky_pr_comment(
        "VisionX25/OpenDatasets",
        777,
        "tok",
        expected_repo_id=42,
        api_fn=api_real_flow,
        download_fn=lambda u, t, m: art_zip,
    )
    assert pub_res["action"] == "created"
    assert STICKY_MARKER in posted_bodies[0]
    assert "REVIEW REQUIRED" in posted_bodies[0]
    assert "not** independent human scientific certification" in posted_bodies[0]

    # Scenario 2: Blocking report (unsafe SSRF URL) also accepted & rendered as BLOCKED
    bad_ds = json.loads(json.dumps(base_ds))
    bad_ds["id"] = "ds-unsafe"
    bad_ds["slug"] = "ds-unsafe"
    bad_ds["homepage_url"] = "http://169.254.169.254/latest/meta-data/"
    (repo / "data" / "datasets" / "ds-unsafe.json").write_text(json.dumps(bad_ds, indent=2) + "\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-m", "add unsafe"], cwd=repo, check=True, capture_output=True)
    head2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()

    rep_blk = run_scientific_premerge_review(
        repo, base_sha=base_sha, head_sha=head2, evaluated_merge_sha=head2, pr_number=55, run_id=778, run_attempt=1
    )
    assert rep_blk["overall_status"] == "blocked"
    validated_blk = validate_report_schema(
        rep_blk, trusted_pr_number=55, trusted_head_sha=head2, trusted_base_sha=base_sha, trusted_merge_sha=head2
    )
    assert "BLOCKED" in render_trusted_pr_comment(validated_blk, pr_number=55)

    # Depth boundary test: exact MAX_JSON_DEPTH passes, MAX_JSON_DEPTH + 1 fails
    def _wrap_depth(val, levels):
        for _ in range(levels):
            val = {"nested": val}
        return val

    ok_depth_rep = _base_report()
    ok_depth_rep["resource_usage"] = _wrap_depth(1, MAX_JSON_DEPTH - 1)
    assert _measure_json_depth(ok_depth_rep) == MAX_JSON_DEPTH
    validate_report_schema(ok_depth_rep, trusted_pr_number=10, trusted_head_sha="abc123", trusted_base_sha="base000")

    too_deep_rep = _base_report()
    too_deep_rep["resource_usage"] = _wrap_depth(1, MAX_JSON_DEPTH)
    assert _measure_json_depth(too_deep_rep) == MAX_JSON_DEPTH + 1
    with pytest.raises(ArtifactSecurityError, match="maximum nesting depth"):
        validate_report_schema(too_deep_rep, trusted_pr_number=10, trusted_head_sha="abc123", trusted_base_sha="base000")
