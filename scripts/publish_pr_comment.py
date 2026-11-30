#!/usr/bin/env python3
"""Trusted sticky PR comment publisher for workflow_run (Phase 5A hardened).

Executes exclusively on trusted default-branch code, validates artifact metadata
and ZIP archives BEFORE extraction (preventing traversal, symlinks, and
decompression bombs), validates structured report JSON against a strict bounded
schema, renders comments exclusively from a trusted default-branch template, and
serializes/rechecks PR head state before mutating a single bot-owned comment.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import re
import stat
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

STICKY_MARKER = "<!-- opendatasets-scientific-premerge-review -->"
MAX_COMPRESSED_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_ARCHIVE_ENTRIES = 5
MAX_COMMENT_CHARS = 60000
EXPECTED_WORKFLOW_NAME = "CI"
EXPECTED_WORKFLOW_PATH = ".github/workflows/ci.yml"
EXPECTED_EVENT = "pull_request"
EXPECTED_BOT_LOGIN = "github-actions[bot]"
ALLOWED_ARTIFACT_FILES = frozenset({"pr-scientific-review.json", "pr-scientific-review.md"})

_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_`])@([A-Za-z0-9][A-Za-z0-9_-]{0,38})")
_HTML_TAG_RE = re.compile(r"<[^>]+>")


class ArtifactSecurityError(ValueError):
    """Raised when an untrusted artifact or archive fails security validation."""


class StaleWorkflowRunError(RuntimeError):
    """Raised when a workflow run is superseded by a newer PR head or closed PR."""


class AmbiguousPRAssociationError(RuntimeError):
    """Raised when PR association cannot be established unambiguously."""


def escape_untrusted_text(val: Any, max_len: int = 240) -> str:
    """Escape untrusted strings so they cannot inject mentions, HTML, links, images, headings, or markers."""
    s = str(val if val is not None else "")
    s = s.replace(STICKY_MARKER, "")
    s = _HTML_TAG_RE.sub("", s)
    s = _MENTION_RE.sub("@\u200b\\1", s)
    # Neutralize Markdown link/image/heading/code/comment control characters
    for ch, rep in (
        ("\r", " "),
        ("\n", " "),
        ("[", "("),
        ("]", ")"),
        ("`", "'"),
        ("<", "&lt;"),
        (">", "&gt;"),
    ):
        s = s.replace(ch, rep)
    s = re.sub(r"^\s*#+\s*", "", s)
    s = s.replace("![", "! (")
    s = " ".join(s.split())
    if len(s) > max_len:
        s = s[: max_len - 3] + "..."
    return s


def sanitize_untrusted_markdown(raw_md: str, max_chars: int = MAX_COMMENT_CHARS) -> str:
    """Sanitize legacy untrusted Markdown helper (retained for compatibility)."""
    if not isinstance(raw_md, str):
        raise ArtifactSecurityError("Markdown report must be a string.")
    cleaned = re.sub(
        r"<(script|iframe|object|embed|style|link|meta|form)\b[^>]*>.*?</\1>|"
        r"<(script|iframe|object|embed|style|link|meta|form)\b[^>]*>",
        "[removed-html]",
        raw_md,
        flags=re.IGNORECASE | re.DOTALL,
    )
    cleaned = cleaned.replace(STICKY_MARKER, "")
    cleaned = _MENTION_RE.sub("@\u200b\\1", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 64] + "\n\n... (truncated to fit PR comment limit)"
    return f"{STICKY_MARKER}\n{cleaned}\n"


def inspect_and_extract_artifact_zip(
    zip_bytes: bytes,
    dest_dir: Path,
    max_compressed_bytes: int = MAX_COMPRESSED_BYTES,
    max_uncompressed_bytes: int = MAX_ARTIFACT_BYTES,
) -> Path:
    """Validate an untrusted ZIP archive BEFORE extraction and extract only allowed regular files."""
    if len(zip_bytes) > max_compressed_bytes:
        raise ArtifactSecurityError(
            f"Compressed artifact size {len(zip_bytes)} exceeds {max_compressed_bytes} byte limit."
        )

    try:
        zf = zipfile.ZipFile(io.BytesIO(zip_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise ArtifactSecurityError(f"Malformed ZIP archive: {exc}") from exc

    with zf:
        infos = zf.infolist()
        if not infos:
            raise ArtifactSecurityError("Artifact archive is empty.")
        if len(infos) > MAX_ARCHIVE_ENTRIES:
            raise ArtifactSecurityError(f"Archive contains {len(infos)} entries (max {MAX_ARCHIVE_ENTRIES}).")

        seen_names: set[str] = set()
        declared_total = 0

        for info in infos:
            name = info.filename
            if name in seen_names:
                raise ArtifactSecurityError(f"Duplicate archive entry: {name}")
            seen_names.add(name)

            if info.is_dir():
                raise ArtifactSecurityError(f"Unexpected directory entry in archive: {name}")
            if name.startswith("/") or name.startswith("\\") or "\\" in name or ".." in name.split("/"):
                raise ArtifactSecurityError(f"Path traversal or absolute path in archive: {name}")
            if name not in ALLOWED_ARTIFACT_FILES:
                raise ArtifactSecurityError(f"Unexpected file in archive: {name}")

            # Check Unix file mode bits for symlinks or special files
            unix_mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(unix_mode) or (unix_mode != 0 and not stat.S_ISREG(unix_mode)):
                raise ArtifactSecurityError(f"Symlink or non-regular file in archive: {name}")

            if info.file_size < 0 or info.file_size > max_uncompressed_bytes:
                raise ArtifactSecurityError(f"Archive entry '{name}' exceeds uncompressed size limit.")
            declared_total += info.file_size

        if declared_total > max_uncompressed_bytes:
            raise ArtifactSecurityError(
                f"Total declared uncompressed size {declared_total} exceeds {max_uncompressed_bytes} bytes."
            )

        # Extract in bounded chunks to prevent decompression bombs (zip bombs)
        actual_total = 0
        for info in infos:
            out_path = (dest_dir / info.filename).resolve()
            if out_path.parent != dest_dir.resolve():
                raise ArtifactSecurityError(f"Resolved path escapes destination directory: {info.filename}")

            with zf.open(info, mode="r") as src, open(out_path, "wb") as dst:
                while True:
                    chunk = src.read(65536)
                    if not chunk:
                        break
                    actual_total += len(chunk)
                    if actual_total > max_uncompressed_bytes:
                        raise ArtifactSecurityError(
                            f"Decompressed artifact exceeded {max_uncompressed_bytes} byte limit (zip bomb blocked)."
                        )
                    dst.write(chunk)

    return dest_dir


def validate_report_schema(
    report: Any,
    trusted_pr_number: int,
    trusted_head_sha: str,
    trusted_base_sha: str | None = None,
) -> dict[str, Any]:
    """Validate untrusted JSON report against a strict bounded schema."""
    if not isinstance(report, dict):
        raise ArtifactSecurityError("Audit JSON root must be an object.")

    required_keys = {
        "schema_version",
        "base_sha",
        "head_sha",
        "overall_status",
        "affected_dataset_ids",
        "validator_outcome",
        "url_validation",
        "doi_validation",
        "duplicate_screening",
        "blocking_findings",
        "review_findings",
        "inconclusive_findings",
        "resource_usage",
    }
    missing = required_keys - set(report.keys())
    if missing:
        raise ArtifactSecurityError(f"Audit JSON missing required fields: {sorted(missing)}")

    if report.get("schema_version") != "1.0":
        raise ArtifactSecurityError(f"Unsupported schema_version: {report.get('schema_version')!r}")

    if report.get("overall_status") not in ("passed", "needs_review", "blocked"):
        raise ArtifactSecurityError(f"Invalid overall_status: {report.get('overall_status')!r}")

    artifact_head = report.get("head_sha")
    if not isinstance(artifact_head, str) or not artifact_head.strip() or artifact_head.strip() != trusted_head_sha:
        raise ArtifactSecurityError(
            f"Artifact head_sha {artifact_head!r} does not match trusted head SHA {trusted_head_sha!r}."
        )

    artifact_base = report.get("base_sha")
    if not isinstance(artifact_base, str) or not artifact_base.strip():
        raise ArtifactSecurityError("Artifact base_sha must be a non-empty string.")
    if trusted_base_sha and artifact_base.strip() != trusted_base_sha:
        raise ArtifactSecurityError(
            f"Artifact base_sha {artifact_base!r} does not match trusted PR base SHA {trusted_base_sha!r}."
        )

    artifact_pr = report.get("pr_number")
    if artifact_pr is not None:
        if isinstance(artifact_pr, bool) or not isinstance(artifact_pr, int) or artifact_pr != trusted_pr_number:
            raise ArtifactSecurityError(
                f"Artifact pr_number {artifact_pr!r} mismatches trusted PR #{trusted_pr_number}."
            )

    if not isinstance(report["affected_dataset_ids"], list) or not all(
        isinstance(x, str) for x in report["affected_dataset_ids"]
    ):
        raise ArtifactSecurityError("affected_dataset_ids must be a list of strings.")

    for dict_key in ("validator_outcome", "url_validation", "doi_validation", "duplicate_screening", "resource_usage"):
        if not isinstance(report[dict_key], dict):
            raise ArtifactSecurityError(f"{dict_key} must be an object.")

    for list_key in ("blocking_findings", "review_findings", "inconclusive_findings"):
        val = report[list_key]
        if not isinstance(val, list):
            raise ArtifactSecurityError(f"{list_key} must be a list.")
        for item in val:
            if not isinstance(item, dict) or not isinstance(item.get("category"), str) or not isinstance(
                item.get("message"), str
            ):
                raise ArtifactSecurityError(f"Invalid finding entry in {list_key}.")

    return report


def render_trusted_pr_comment(report: dict[str, Any], pr_number: int) -> str:
    """Render the sticky PR comment exclusively from a trusted template and validated JSON."""
    status = str(report["overall_status"]).upper()
    badge = {"PASSED": "PASS", "NEEDS_REVIEW": "REVIEW REQUIRED", "BLOCKED": "BLOCKED"}.get(status, status)

    val = report["validator_outcome"]
    url_val = report["url_validation"]
    doi_val = report["doi_validation"]
    dup = report["duplicate_screening"]
    res = report["resource_usage"]
    affected = report["affected_dataset_ids"]

    lines: list[str] = [
        STICKY_MARKER,
        f"## OpenDatasets Scientific Pre-Merge Review — `{badge}`",
        "",
        "> **Automated Pre-Merge Findings Only:** This report reflects automated structural, network, and similarity checks and is **not** independent human scientific certification.",
        "",
        f"- **Pull Request:** #{int(pr_number)}",
        f"- **Evaluated Base SHA:** `{escape_untrusted_text(report['base_sha'], 64)}`",
        f"- **Evaluated Head SHA:** `{escape_untrusted_text(report['head_sha'], 64)}`",
        f"- **Affected Datasets:** `{len(affected)}`",
        "",
        "### Quality & Verification Summary",
        "| Check | Outcome | Details |",
        "| :--- | :--- | :--- |",
        (
            f"| Schema & Ratchet | "
            f"{'PASS' if int(val.get('fatal_errors', 0)) == 0 and int(val.get('new_violations', 0)) == 0 else 'FAIL'} | "
            f"{int(val.get('total_checked', 0))} checked, {int(val.get('fatal_errors', 0))} fatal, "
            f"{int(val.get('new_violations', 0))} new, {int(val.get('baseline_violations', 0))} baseline |"
        ),
        (
            f"| Live URL Validation | {int(url_val.get('checked_count', 0))} checked | "
            f"{escape_untrusted_text(json.dumps(url_val.get('summary', {}), sort_keys=True), 180)} |"
        ),
        (
            f"| DOI Verification | {int(doi_val.get('checked_count', 0))} checked | "
            f"{escape_untrusted_text(json.dumps(doi_val.get('summary', {}), sort_keys=True), 180)} |"
        ),
        (
            f"| Semantic Duplicates | {int(dup.get('matches_count', 0))} matches | "
            f"{int(dup.get('candidate_pairs_generated', 0))} candidates, "
            f"{int(dup.get('comparisons_evaluated', 0))} evaluated |"
        ),
    ]

    for heading, key in (
        ("Blocking Findings", "blocking_findings"),
        ("Scientific Review Findings", "review_findings"),
        ("Inconclusive External Checks", "inconclusive_findings"),
    ):
        items = report.get(key, [])
        if items:
            lines.extend(["", f"### {heading} ({len(items)})"])
            for item in items[:20]:
                cat = escape_untrusted_text(item.get("category"), 60)
                did = escape_untrusted_text(item.get("dataset_id", ""), 80)
                msg = escape_untrusted_text(item.get("message"), 220)
                lines.append(f"- **[{cat}]** `{did}`: {msg}")
            if len(items) > 20:
                lines.append(f"- ... and {len(items) - 20} more item(s) in workflow artifact.")

    lines.extend(
        [
            "",
            (
                f"_Resource usage: {int(res.get('total_elapsed_ms', 0))} ms | "
                f"{int(res.get('url_requests', 0))} URL checks | "
                f"{int(res.get('doi_requests', 0))} DOI checks | "
                f"{int(res.get('duplicate_comparisons', 0))} duplicate comparisons._"
            ),
        ]
    )

    body = "\n".join(lines).strip() + "\n"
    if len(body) > MAX_COMMENT_CHARS:
        body = body[: MAX_COMMENT_CHARS - 64] + "\n\n... (truncated to respect comment size limit)\n"
    return body


def validate_artifact_files(
    artifact_dir: Path,
    expected_repo: str,
    trusted_pr_number: int,
    trusted_head_sha: str,
    trusted_base_sha: str | None = None,
) -> tuple[dict[str, Any], str]:
    """Validate pre-extracted artifact directory and render trusted PR comment."""
    if not artifact_dir.is_dir():
        raise ArtifactSecurityError(f"Artifact directory does not exist: {artifact_dir}")

    total_size = 0
    for item in artifact_dir.rglob("*"):
        if item.is_symlink():
            raise ArtifactSecurityError(f"Symlink detected in untrusted artifact: {item.name}")
        if item.is_file():
            if item.name not in ALLOWED_ARTIFACT_FILES:
                raise ArtifactSecurityError(f"Unexpected file in artifact directory: {item.name}")
            total_size += item.stat().st_size
    if total_size > MAX_ARTIFACT_BYTES:
        raise ArtifactSecurityError(f"Artifact size {total_size} bytes exceeds {MAX_ARTIFACT_BYTES} byte limit.")

    json_path = artifact_dir / "pr-scientific-review.json"
    if not json_path.is_file():
        raise ArtifactSecurityError("Required pr-scientific-review.json artifact is missing.")

    try:
        raw_report = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ArtifactSecurityError(f"Malformed JSON in audit artifact: {exc}") from exc

    report = validate_report_schema(
        raw_report,
        trusted_pr_number=trusted_pr_number,
        trusted_head_sha=trusted_head_sha,
        trusted_base_sha=trusted_base_sha,
    )
    trusted_comment = render_trusted_pr_comment(report, pr_number=trusted_pr_number)
    return report, trusted_comment


def _default_github_api(
    method: str,
    url: str,
    token: str,
    payload: dict[str, Any] | None = None,
) -> tuple[int, Any]:
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "OpenDatasets-PR-Comment-Publisher/1.0",
    }
    data_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data_bytes is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data_bytes, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            return int(resp.status), json.loads(body) if body else {}
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(body) if body else {}
        except Exception:
            parsed = {"raw": body}
        return int(err.code), parsed


def _default_download_bytes(url: str, token: str, max_bytes: int = MAX_COMPRESSED_BYTES) -> bytes:
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "User-Agent": "OpenDatasets-PR-Comment-Publisher/1.0",
        },
        method="GET",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        buf = bytearray()
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            buf.extend(chunk)
            if len(buf) > max_bytes:
                raise ArtifactSecurityError(f"Downloaded archive exceeded {max_bytes} byte limit.")
        return bytes(buf)


def _resolve_pr_for_run(
    api_base: str,
    run_data: dict[str, Any],
    run_head_sha: str,
    token: str,
    api_fn: Callable[[str, str, str, dict[str, Any] | None], tuple[int, Any]],
) -> dict[str, Any]:
    """Resolve unambiguous open PR matching the workflow run, supporting fork PRs."""
    prs = run_data.get("pull_requests")
    if isinstance(prs, list) and len(prs) == 1 and isinstance(prs[0], dict) and prs[0].get("number"):
        pr_num = int(prs[0]["number"])
        pr_status, pr_data = api_fn("GET", f"{api_base}/pulls/{pr_num}", token, None)
        if pr_status != 200 or not isinstance(pr_data, dict):
            raise ArtifactSecurityError(f"Failed to fetch PR #{pr_num} metadata (HTTP {pr_status}).")
        return pr_data

    # Fallback for fork PRs where workflow_run.pull_requests may be empty: scan open PRs by head SHA
    matches: list[dict[str, Any]] = []
    for page in range(1, 11):
        st, page_prs = api_fn("GET", f"{api_base}/pulls?state=open&per_page=100&page={page}", token, None)
        if st != 200 or not isinstance(page_prs, list):
            raise AmbiguousPRAssociationError(f"Failed to list open PRs (HTTP {st}).")
        for pr in page_prs:
            if isinstance(pr, dict) and pr.get("head", {}).get("sha") == run_head_sha:
                matches.append(pr)
        if len(page_prs) < 100:
            break

    if len(matches) != 1:
        raise AmbiguousPRAssociationError(
            f"Could not unambiguously associate run head {run_head_sha} with a single open PR (found {len(matches)})."
        )
    return matches[0]


def publish_sticky_pr_comment(
    repo: str,
    run_id: int,
    token: str,
    artifact_dir: Path | None = None,
    expected_repo_id: int | None = None,
    expected_workflow_name: str = EXPECTED_WORKFLOW_NAME,
    expected_workflow_path: str = EXPECTED_WORKFLOW_PATH,
    expected_event: str = EXPECTED_EVENT,
    expected_bot_login: str = EXPECTED_BOT_LOGIN,
    api_fn: Callable[[str, str, str, dict[str, Any] | None], tuple[int, Any]] = _default_github_api,
    download_fn: Callable[[str, str, int], bytes] = _default_download_bytes,
) -> dict[str, Any]:
    """Verify workflow run, repository, PR, artifact archive, and publish/update sticky PR comment."""
    if not repo or "/" not in repo:
        raise ArtifactSecurityError(f"Missing or invalid repository identity: {repo!r}")

    api_base = f"https://api.github.com/repos/{repo}"

    # 1. Verify repository identity & ID
    r_status, repo_data = api_fn("GET", api_base, token, None)
    if r_status != 200 or not isinstance(repo_data, dict):
        raise ArtifactSecurityError(f"Failed to verify repository '{repo}' (HTTP {r_status}).")
    if repo_data.get("full_name") != repo or not repo_data.get("id"):
        raise ArtifactSecurityError(f"Repository identity mismatch in API response: {repo_data.get('full_name')!r}")
    if expected_repo_id is not None and int(repo_data["id"]) != int(expected_repo_id):
        raise ArtifactSecurityError(f"Repository ID mismatch: {repo_data['id']} != {expected_repo_id}")

    # 2. Fetch and verify trusted workflow run metadata
    status, run_data = api_fn("GET", f"{api_base}/actions/runs/{run_id}", token, None)
    if status != 200 or not isinstance(run_data, dict):
        raise ArtifactSecurityError(f"Failed to fetch workflow run {run_id} (HTTP {status}).")

    if int(run_data.get("id") or 0) != int(run_id):
        raise ArtifactSecurityError("Workflow run ID mismatch.")
    if run_data.get("name") != expected_workflow_name:
        raise ArtifactSecurityError(
            f"Unexpected workflow name {run_data.get('name')!r}, expected {expected_workflow_name!r}."
        )
    if run_data.get("path") != expected_workflow_path:
        raise ArtifactSecurityError(
            f"Unexpected workflow path {run_data.get('path')!r}, expected {expected_workflow_path!r}."
        )
    if run_data.get("event") != expected_event:
        raise ArtifactSecurityError(
            f"Unexpected workflow event {run_data.get('event')!r}, expected {expected_event!r}."
        )
    if run_data.get("status") != "completed":
        raise ArtifactSecurityError(f"Workflow run {run_id} status is {run_data.get('status')!r}, not 'completed'.")

    run_repo = run_data.get("repository", {})
    if not isinstance(run_repo, dict) or run_repo.get("full_name") != repo or run_repo.get("id") != repo_data["id"]:
        raise ArtifactSecurityError("Workflow run repository identity/ID mismatch.")

    run_head_sha = str(run_data.get("head_sha") or "").strip()
    if not run_head_sha:
        raise ArtifactSecurityError("Workflow run missing head_sha.")

    # 3. Resolve PR and verify open state & current head SHA
    pr_data = _resolve_pr_for_run(api_base, run_data, run_head_sha, token, api_fn)
    pr_number = int(pr_data["number"])
    if pr_data.get("state") != "open":
        raise StaleWorkflowRunError(f"PR #{pr_number} is no longer open (state={pr_data.get('state')!r}).")

    current_pr_head = str(pr_data.get("head", {}).get("sha") or "").strip()
    if not current_pr_head or current_pr_head != run_head_sha:
        raise StaleWorkflowRunError(
            f"Stale workflow run {run_id} (head {run_head_sha}) superseded by PR #{pr_number} head {current_pr_head}."
        )

    # 4. Obtain and validate artifact (either pre-extracted dir or bounded API ZIP download)
    if artifact_dir is not None:
        _, comment_body = validate_artifact_files(
            artifact_dir=artifact_dir,
            expected_repo=repo,
            trusted_pr_number=pr_number,
            trusted_head_sha=run_head_sha,
        )
    else:
        a_status, art_resp = api_fn("GET", f"{api_base}/actions/runs/{run_id}/artifacts", token, None)
        if a_status != 200 or not isinstance(art_resp, dict):
            raise ArtifactSecurityError(f"Failed to list artifacts for run {run_id} (HTTP {a_status}).")
        expected_art_name = f"scientific-review-{run_id}"
        matching_arts = [
            a for a in (art_resp.get("artifacts") or [])
            if isinstance(a, dict) and a.get("name") == expected_art_name
        ]
        if not matching_arts:
            return {"action": "skipped_no_artifact", "pr_number": pr_number, "head_sha": run_head_sha}
        art = matching_arts[0]
        if art.get("expired"):
            raise ArtifactSecurityError(f"Artifact {expected_art_name} is expired.")
        if int(art.get("size_in_bytes") or 0) > MAX_COMPRESSED_BYTES:
            raise ArtifactSecurityError(
                f"Artifact {expected_art_name} compressed size {art.get('size_in_bytes')} exceeds {MAX_COMPRESSED_BYTES}."
            )
        dl_url = str(art.get("archive_download_url") or "")
        if not dl_url:
            raise ArtifactSecurityError("Artifact missing archive_download_url.")
        zip_bytes = download_fn(dl_url, token, MAX_COMPRESSED_BYTES)
        with tempfile.TemporaryDirectory() as tmp_dir:
            extracted_dir = inspect_and_extract_artifact_zip(zip_bytes, Path(tmp_dir))
            _, comment_body = validate_artifact_files(
                artifact_dir=extracted_dir,
                expected_repo=repo,
                trusted_pr_number=pr_number,
                trusted_head_sha=run_head_sha,
            )

    # 5. Paginate existing comments and find exact bot-owned sticky comment
    existing_comment_id: int | None = None
    for page in range(1, 21):
        c_status, comments = api_fn("GET", f"{api_base}/issues/{pr_number}/comments?per_page=100&page={page}", token, None)
        if c_status != 200 or not isinstance(comments, list):
            raise RuntimeError(f"Failed to list comments on PR #{pr_number} (HTTP {c_status}).")
        for c in comments:
            if isinstance(c, dict) and STICKY_MARKER in str(c.get("body") or ""):
                user_login = str((c.get("user") or {}).get("login") or "")
                if user_login == expected_bot_login:
                    existing_comment_id = int(c["id"])
                    break
        if existing_comment_id is not None or len(comments) < 100:
            break

    # 6. Recheck PR state and head SHA immediately before comment mutation
    re_status, re_pr = api_fn("GET", f"{api_base}/pulls/{pr_number}", token, None)
    if re_status != 200 or not isinstance(re_pr, dict):
        raise RuntimeError(f"Failed to recheck PR #{pr_number} before comment mutation (HTTP {re_status}).")
    if re_pr.get("state") != "open":
        raise StaleWorkflowRunError(f"PR #{pr_number} closed before comment mutation.")
    re_head = str(re_pr.get("head", {}).get("sha") or "").strip()
    if re_head != run_head_sha:
        raise StaleWorkflowRunError(
            f"PR #{pr_number} head changed from {run_head_sha} to {re_head} before comment mutation."
        )

    if existing_comment_id is not None:
        u_status, _ = api_fn(
            "PATCH",
            f"{api_base}/issues/comments/{existing_comment_id}",
            token,
            {"body": comment_body},
        )
        if u_status not in (200, 201):
            raise RuntimeError(f"Failed to update sticky comment {existing_comment_id} (HTTP {u_status}).")
        return {"action": "updated", "comment_id": existing_comment_id, "pr_number": pr_number, "head_sha": run_head_sha}

    p_status, created = api_fn(
        "POST",
        f"{api_base}/issues/{pr_number}/comments",
        token,
        {"body": comment_body},
    )
    if p_status not in (200, 201):
        raise RuntimeError(f"Failed to create sticky comment on PR #{pr_number} (HTTP {p_status}).")
    return {
        "action": "created",
        "comment_id": created.get("id") if isinstance(created, dict) else None,
        "pr_number": pr_number,
        "head_sha": run_head_sha,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Secure sticky PR comment publisher")
    parser.add_argument("--repo", required=True, help="owner/repo")
    parser.add_argument("--repo-id", type=int, default=None, help="Expected numeric GitHub repository ID")
    parser.add_argument("--run-id", type=int, required=True, help="Originating workflow run ID")
    parser.add_argument("--artifact-dir", type=Path, default=None, help="Optional pre-extracted directory")
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        print("[ERROR] GITHUB_TOKEN is required to publish PR comment.", file=sys.stderr)
        return 1

    try:
        res = publish_sticky_pr_comment(
            repo=args.repo,
            run_id=args.run_id,
            token=token,
            artifact_dir=args.artifact_dir,
            expected_repo_id=args.repo_id,
        )
        print(f"[COMMENT PUBLISHER] {json.dumps(res)}")
        return 0
    except (StaleWorkflowRunError, AmbiguousPRAssociationError) as exc:
        print(f"[COMMENT PUBLISHER] Skipped safely: {exc}")
        return 0
    except ArtifactSecurityError as exc:
        print(f"[ERROR] Security validation rejected artifact: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[ERROR] Comment publication failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
