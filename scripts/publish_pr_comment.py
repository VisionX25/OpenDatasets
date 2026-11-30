#!/usr/bin/env python3
"""Trusted sticky PR comment publisher for workflow_run (Phase 5).

Executes exclusively on trusted default-branch code, treats downloaded audit
artifacts as untrusted data, verifies workflow run / repository / PR / SHA
authenticity against the GitHub API, prevents stale runs from overwriting newer
reviews, sanitizes Markdown, and updates a single sticky comment.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable

STICKY_MARKER = "<!-- opendatasets-scientific-premerge-review -->"
MAX_ARTIFACT_BYTES = 2 * 1024 * 1024  # 2 MiB
MAX_COMMENT_CHARS = 60000
EXPECTED_WORKFLOW_NAME = "CI"
EXPECTED_EVENT = "pull_request"

_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_`])@([A-Za-z0-9][A-Za-z0-9_-]{0,38})")
_HTML_TAG_RE = re.compile(r"<(script|iframe|object|embed|style|link|meta|form)\b[^>]*>.*?</\1>|<(script|iframe|object|embed|style|link|meta|form)\b[^>]*>", re.IGNORECASE | re.DOTALL)


class ArtifactSecurityError(ValueError):
    """Raised when an untrusted artifact fails security or authenticity checks."""


class StaleWorkflowRunError(RuntimeError):
    """Raised when a workflow run is older than the current PR head commit."""


def sanitize_untrusted_markdown(raw_md: str, max_chars: int = MAX_COMMENT_CHARS) -> str:
    """Sanitize untrusted Markdown to prevent mentions, dangerous HTML, and oversized comments."""
    if not isinstance(raw_md, str):
        raise ArtifactSecurityError("Markdown report must be a string.")
    cleaned = _HTML_TAG_RE.sub("[removed-html]", raw_md)
    # Remove any injected sticky marker from untrusted content
    cleaned = cleaned.replace(STICKY_MARKER, "")
    # Neutralize @mentions so untrusted PR metadata cannot ping arbitrary GitHub users/teams
    cleaned = _MENTION_RE.sub("@\u200b\\1", cleaned)
    cleaned = cleaned.strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[: max_chars - 64] + "\n\n... (truncated to fit PR comment limit)"
    return f"{STICKY_MARKER}\n{cleaned}\n"


def validate_artifact_files(
    artifact_dir: Path,
    expected_repo: str,
    trusted_pr_number: int,
    trusted_head_sha: str,
) -> tuple[dict[str, Any], str]:
    """Validate untrusted audit JSON and Markdown files in artifact_dir."""
    if not artifact_dir.is_dir():
        raise ArtifactSecurityError(f"Artifact directory does not exist: {artifact_dir}")

    # Check total size and forbid symlinks/path traversal
    total_size = 0
    for item in artifact_dir.rglob("*"):
        if item.is_symlink():
            raise ArtifactSecurityError(f"Symlink detected in untrusted artifact: {item.name}")
        if item.is_file():
            total_size += item.stat().st_size
    if total_size > MAX_ARTIFACT_BYTES:
        raise ArtifactSecurityError(f"Artifact size {total_size} bytes exceeds {MAX_ARTIFACT_BYTES} byte limit.")

    json_path = artifact_dir / "pr-scientific-review.json"
    md_path = artifact_dir / "pr-scientific-review.md"
    if not json_path.is_file() or not md_path.is_file():
        raise ArtifactSecurityError("Required review artifact files (JSON/MD) are missing.")

    try:
        report = json.loads(json_path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise ArtifactSecurityError(f"Malformed JSON in audit artifact: {exc}") from exc

    if not isinstance(report, dict):
        raise ArtifactSecurityError("Audit JSON root must be an object.")

    required_keys = {"schema_version", "base_sha", "head_sha", "overall_status", "affected_dataset_ids"}
    missing = required_keys - set(report.keys())
    if missing:
        raise ArtifactSecurityError(f"Audit JSON missing required fields: {sorted(missing)}")

    if report.get("overall_status") not in ("passed", "needs_review", "blocked"):
        raise ArtifactSecurityError(f"Invalid overall_status in audit JSON: {report.get('overall_status')}")

    # Verify evaluated head SHA matches trusted workflow_run / PR head SHA
    artifact_head = str(report.get("head_sha") or "").strip()
    if not artifact_head or artifact_head != trusted_head_sha:
        raise ArtifactSecurityError(
            f"Artifact head_sha '{artifact_head}' does not match trusted head SHA '{trusted_head_sha}'."
        )

    # Do not trust artifact pr_number alone; if present, it must match trusted PR number
    artifact_pr = report.get("pr_number")
    if artifact_pr is not None and int(artifact_pr) != int(trusted_pr_number):
        raise ArtifactSecurityError(
            f"Artifact pr_number '{artifact_pr}' mismatches trusted PR #{trusted_pr_number}."
        )

    md_raw = md_path.read_text(encoding="utf-8")
    sanitized_md = sanitize_untrusted_markdown(md_raw)
    return report, sanitized_md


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


def publish_sticky_pr_comment(
    repo: str,
    run_id: int,
    artifact_dir: Path,
    token: str,
    expected_workflow_name: str = EXPECTED_WORKFLOW_NAME,
    expected_event: str = EXPECTED_EVENT,
    api_fn: Callable[[str, str, str, dict[str, Any] | None], tuple[int, Any]] = _default_github_api,
) -> dict[str, Any]:
    """Verify workflow run authenticity via GitHub API and publish/update sticky PR comment."""
    api_base = f"https://api.github.com/repos/{repo}"

    # 1. Fetch trusted workflow run metadata
    status, run_data = api_fn("GET", f"{api_base}/actions/runs/{run_id}", token, None)
    if status != 200 or not isinstance(run_data, dict):
        raise ArtifactSecurityError(f"Failed to fetch workflow run {run_id} (HTTP {status}).")

    if run_data.get("name") != expected_workflow_name:
        raise ArtifactSecurityError(
            f"Unexpected workflow name '{run_data.get('name')}', expected '{expected_workflow_name}'."
        )
    if run_data.get("event") != expected_event:
        raise ArtifactSecurityError(
            f"Unexpected workflow event '{run_data.get('event')}', expected '{expected_event}'."
        )
    run_repo = run_data.get("repository", {}).get("full_name")
    if run_repo and run_repo != repo:
        raise ArtifactSecurityError(f"Repository mismatch: '{run_repo}' != '{repo}'.")

    run_head_sha = str(run_data.get("head_sha") or "").strip()
    prs = run_data.get("pull_requests") or []
    if not prs or not isinstance(prs, list):
        raise ArtifactSecurityError(f"Workflow run {run_id} has no associated pull request in GitHub API metadata.")

    pr_number = int(prs[0]["number"])

    # 2. Fetch current PR metadata to guard against stale runs
    pr_status, pr_data = api_fn("GET", f"{api_base}/pulls/{pr_number}", token, None)
    if pr_status != 200 or not isinstance(pr_data, dict):
        raise ArtifactSecurityError(f"Failed to fetch PR #{pr_number} metadata (HTTP {pr_status}).")

    current_pr_head = str(pr_data.get("head", {}).get("sha") or "").strip()
    if current_pr_head and run_head_sha and current_pr_head != run_head_sha:
        raise StaleWorkflowRunError(
            f"Stale workflow run {run_id} (head {run_head_sha}) superseded by current PR #{pr_number} head {current_pr_head}."
        )

    # 3. Validate untrusted artifact against trusted PR number and head SHA
    _, sanitized_md = validate_artifact_files(
        artifact_dir=artifact_dir,
        expected_repo=repo,
        trusted_pr_number=pr_number,
        trusted_head_sha=run_head_sha,
    )

    # 4. Find existing sticky comment
    c_status, comments = api_fn("GET", f"{api_base}/issues/{pr_number}/comments?per_page=100", token, None)
    if c_status != 200 or not isinstance(comments, list):
        raise RuntimeError(f"Failed to list comments on PR #{pr_number} (HTTP {c_status}).")

    existing_comment_id: int | None = None
    for c in comments:
        if isinstance(c, dict) and STICKY_MARKER in str(c.get("body") or ""):
            user_login = str(c.get("user", {}).get("login") or "")
            if user_login in ("github-actions[bot]", "opendatasets-bot", "") or c.get("user", {}).get("type") == "Bot":
                existing_comment_id = int(c["id"])
                break

    if existing_comment_id is not None:
        u_status, _ = api_fn(
            "PATCH",
            f"{api_base}/issues/comments/{existing_comment_id}",
            token,
            {"body": sanitized_md},
        )
        if u_status not in (200, 201):
            raise RuntimeError(f"Failed to update sticky comment {existing_comment_id} (HTTP {u_status}).")
        return {"action": "updated", "comment_id": existing_comment_id, "pr_number": pr_number, "head_sha": run_head_sha}

    p_status, created = api_fn(
        "POST",
        f"{api_base}/issues/{pr_number}/comments",
        token,
        {"body": sanitized_md},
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
    parser.add_argument("--run-id", type=int, required=True, help="Originating workflow run ID")
    parser.add_argument("--artifact-dir", type=Path, required=True, help="Directory with downloaded audit artifacts")
    args = parser.parse_args(argv)

    token = os.environ.get("GITHUB_TOKEN") or ""
    if not token:
        print("[ERROR] GITHUB_TOKEN is required to publish PR comment.", file=sys.stderr)
        return 1

    try:
        res = publish_sticky_pr_comment(
            repo=args.repo,
            run_id=args.run_id,
            artifact_dir=args.artifact_dir,
            token=token,
        )
        print(f"[COMMENT PUBLISHER] {json.dumps(res)}")
        return 0
    except StaleWorkflowRunError as exc:
        print(f"[COMMENT PUBLISHER] Skipped stale run: {exc}")
        return 0
    except ArtifactSecurityError as exc:
        print(f"[ERROR] Security validation rejected artifact: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"[ERROR] Comment publication failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
