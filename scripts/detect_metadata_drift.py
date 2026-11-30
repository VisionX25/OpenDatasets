#!/usr/bin/env python3
"""Bounded metadata drift detection for Hugging Face and Zenodo providers (Phase 5).

Selects a deterministic rotating batch of provider-backed datasets, queries official
metadata APIs using SSRF-safe bounded HTTP requests, compares revision/version,
availability, license, DOI, and title without modifying authoritative dataset records,
and updates persistent drift state.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.audit_source_links import build_safe_opener  # noqa: E402
from scripts.monitor_source_links import HostRateLimiter  # noqa: E402
from scripts.pr_url_validator import DEFAULT_USER_AGENT, validate_url_security  # noqa: E402
from scripts.validation_helpers import normalize_doi, normalize_title  # noqa: E402

DRIFT_INITIAL_OBSERVATION = "initial_observation"
DRIFT_CONFIRMED_CHANGE = "confirmed_change"
DRIFT_NEW_REVISION = "new_revision"
DRIFT_NO_CHANGE = "no_change"
DRIFT_TEMP_UNAVAILABLE = "temporarily_unavailable"
DRIFT_RATE_LIMITED = "rate_limited"
DRIFT_UNSUPPORTED = "unsupported_metadata"
DRIFT_INCONCLUSIVE = "inconclusive"

DEFAULT_BATCH_SIZE = 15
DEFAULT_MAX_RUNTIME = 300.0
DEFAULT_CONCURRENCY = 3
DEFAULT_TIMEOUT = 8.0
DEFAULT_MAX_API_BYTES = 524288

_HF_DATASET_RE = re.compile(r"^https?://(?:www\.)?huggingface\.co/datasets/([A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)", re.IGNORECASE)
_ZENODO_URL_RE = re.compile(r"^https?://(?:www\.)?zenodo\.org/records?/(\d+)", re.IGNORECASE)
_ZENODO_DOI_RE = re.compile(r"^10\.5281/zenodo\.(\d+)$", re.IGNORECASE)


def extract_provider_targets(datasets_dir: Path) -> list[dict[str, Any]]:
    """Extract deterministic list of Hugging Face and Zenodo provider targets from catalog."""
    targets: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str, str]] = set()

    for path in sorted(datasets_dir.glob("*.json")):
        with open(path, encoding="utf-8") as fp:
            rec = json.load(fp)
        did = str(rec.get("id") or path.stem)
        urls: list[str] = []
        if isinstance(rec.get("homepage_url"), str):
            urls.append(rec["homepage_url"].strip())
        for ref in rec.get("source_references") or []:
            if isinstance(ref, dict) and isinstance(ref.get("url"), str):
                urls.append(ref["url"].strip())

        cit = rec.get("citation") if isinstance(rec.get("citation"), dict) else {}
        doi_raw = cit.get("doi") if isinstance(cit.get("doi"), str) else ""
        norm_doi = normalize_doi(doi_raw) if doi_raw else ""

        lic = rec.get("license") if isinstance(rec.get("license"), dict) else {}
        local_meta = {
            "dataset_id": did,
            "name": str(rec.get("name") or ""),
            "license_spdx": lic.get("spdx_id"),
            "license_name": lic.get("name"),
            "doi": norm_doi or None,
        }

        for u in urls:
            hf_match = _HF_DATASET_RE.match(u)
            if hf_match:
                repo_id = hf_match.group(1).rstrip("/")
                key = (did, "huggingface", repo_id)
                if key not in seen_keys:
                    seen_keys.add(key)
                    targets.append(
                        {
                            **local_meta,
                            "provider": "huggingface",
                            "provider_id": repo_id,
                            "source_url": u,
                            "api_url": f"https://huggingface.co/api/datasets/{repo_id}",
                        }
                    )

            zen_match = _ZENODO_URL_RE.match(u)
            if zen_match:
                rec_id = zen_match.group(1)
                key = (did, "zenodo", rec_id)
                if key not in seen_keys:
                    seen_keys.add(key)
                    targets.append(
                        {
                            **local_meta,
                            "provider": "zenodo",
                            "provider_id": rec_id,
                            "source_url": u,
                            "api_url": f"https://zenodo.org/api/records/{rec_id}",
                        }
                    )

        if norm_doi:
            z_doi = _ZENODO_DOI_RE.match(norm_doi)
            if z_doi:
                rec_id = z_doi.group(1)
                key = (did, "zenodo", rec_id)
                if key not in seen_keys:
                    seen_keys.add(key)
                    targets.append(
                        {
                            **local_meta,
                            "provider": "zenodo",
                            "provider_id": rec_id,
                            "source_url": f"https://zenodo.org/records/{rec_id}",
                            "api_url": f"https://zenodo.org/api/records/{rec_id}",
                        }
                    )

    targets.sort(key=lambda t: (t["dataset_id"], t["provider"], t["provider_id"]))
    return targets


def load_drift_state(state_path: Path) -> dict[str, Any]:
    """Load persistent metadata drift state or initialize empty state."""
    if not state_path.is_file():
        return {"version": "1.0", "last_run_at": None, "cursor_index": 0, "records": {}}
    try:
        data = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("records"), dict):
            return data
    except Exception:
        pass
    return {"version": "1.0", "last_run_at": None, "cursor_index": 0, "records": {}}


def select_rotating_batch(
    targets: list[dict[str, Any]],
    state: dict[str, Any],
    batch_size: int = DEFAULT_BATCH_SIZE,
) -> tuple[list[dict[str, Any]], int]:
    """Select deterministic rotating batch starting from cursor_index."""
    total = len(targets)
    if total == 0 or batch_size <= 0:
        return [], 0
    cursor = int(state.get("cursor_index", 0)) % total
    count = min(batch_size, total)
    batch = [targets[(cursor + i) % total] for i in range(count)]
    next_cursor = (cursor + count) % total
    return batch, next_cursor


def _fetch_provider_api(
    api_url: str,
    opener: urllib.request.OpenerDirector,
    rate_limiter: HostRateLimiter,
    timeout: float = DEFAULT_TIMEOUT,
) -> tuple[int | None, dict[str, Any] | None, str | None]:
    sec_status, sec_reason = validate_url_security(api_url)
    if sec_status != "ok":
        return None, None, f"Security blocked {api_url}: {sec_reason}"

    host = (urllib.parse.urlparse(api_url).hostname or "").lower()
    rate_limiter.acquire(host)

    req = urllib.request.Request(
        api_url,
        headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "application/json"},
        method="GET",
    )
    try:
        with opener.open(req, timeout=timeout) as resp:
            status = getattr(resp, "status", None) or resp.getcode()
            raw = resp.read(DEFAULT_MAX_API_BYTES + 1)
            if len(raw) > DEFAULT_MAX_API_BYTES:
                return int(status), None, "Provider API payload exceeded byte budget"
            data = json.loads(raw.decode("utf-8", errors="replace"))
            return int(status), data if isinstance(data, dict) else None, None
    except urllib.error.HTTPError as err:
        return int(err.code), None, f"HTTP {err.code}"
    except Exception as exc:
        return None, None, str(exc)


def _parse_hf_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    card_data = payload.get("cardData") if isinstance(payload.get("cardData"), dict) else {}
    lic_raw = card_data.get("license")
    if isinstance(lic_raw, list):
        lic_val = ", ".join(str(x) for x in lic_raw if x)
    elif lic_raw is not None:
        lic_val = str(lic_raw)
    else:
        lic_val = None
    return {
        "revision": payload.get("sha") or payload.get("lastModified"),
        "last_modified": payload.get("lastModified"),
        "title": card_data.get("pretty_name") or payload.get("id"),
        "license": lic_val,
        "doi": normalize_doi(str(card_data["doi"])) if card_data.get("doi") else None,
        "disabled": bool(payload.get("disabled", False)),
        "private": bool(payload.get("private", False)),
    }


def _parse_zenodo_metadata(payload: dict[str, Any]) -> dict[str, Any]:
    meta = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
    lic_obj = meta.get("license") if isinstance(meta.get("license"), dict) else {}
    return {
        "revision": meta.get("version") or payload.get("updated") or str(payload.get("revision") or ""),
        "last_modified": payload.get("updated"),
        "title": meta.get("title"),
        "license": lic_obj.get("id"),
        "doi": normalize_doi(str(payload["doi"])) if payload.get("doi") else None,
        "disabled": False,
        "private": False,
    }


def check_target_drift(
    target: dict[str, Any],
    prev_snapshot: dict[str, Any] | None,
    opener: urllib.request.OpenerDirector,
    rate_limiter: HostRateLimiter,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    """Check one provider target for metadata drift against local catalog and prior snapshot."""
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    provider = target["provider"]
    api_url = target["api_url"]
    status, payload, err = _fetch_provider_api(api_url, opener, rate_limiter, timeout=timeout)

    base = {
        "dataset_id": target["dataset_id"],
        "provider": provider,
        "provider_id": target["provider_id"],
        "api_url": api_url,
        "checked_at": now_iso,
        "status_code": status,
        "changes": [],
        "remote_snapshot": prev_snapshot,
    }

    if status == 429:
        return {**base, "outcome": DRIFT_RATE_LIMITED, "error": err}
    if status in (500, 502, 503, 504) or status is None:
        return {**base, "outcome": DRIFT_TEMP_UNAVAILABLE, "error": err or f"HTTP {status}"}
    if status in (404, 410):
        return {
            **base,
            "outcome": DRIFT_CONFIRMED_CHANGE,
            "changes": [f"Upstream resource unavailable (HTTP {status})."],
            "error": err,
        }
    if status in (401, 403):
        return {
            **base,
            "outcome": DRIFT_CONFIRMED_CHANGE,
            "changes": [f"Upstream access restricted or gated (HTTP {status})."],
            "error": err,
        }
    if status != 200 or payload is None:
        return {**base, "outcome": DRIFT_INCONCLUSIVE, "error": err or f"Unexpected HTTP {status}"}

    remote = _parse_hf_metadata(payload) if provider == "huggingface" else _parse_zenodo_metadata(payload)
    changes: list[str] = []

    if remote.get("disabled"):
        changes.append("Upstream dataset marked disabled.")

    # Compare against local catalog metadata
    local_lic = (target.get("license_spdx") or "").strip().lower()
    remote_lic = (remote.get("license") or "").strip().lower()
    if local_lic and remote_lic and local_lic != remote_lic and remote_lic not in ("other", "unknown"):
        changes.append(f"License differs: local='{target.get('license_spdx')}', remote='{remote.get('license')}'")

    local_doi = target.get("doi")
    remote_doi = remote.get("doi")
    if local_doi and remote_doi and local_doi != remote_doi:
        changes.append(f"DOI differs: local='{local_doi}', remote='{remote_doi}'")

    local_title = normalize_title(target.get("name") or "")
    remote_title = normalize_title(str(remote.get("title") or ""))
    if local_title and remote_title and local_title != remote_title:
        # Compare against previous snapshot title so harmless naming conventions don't re-trigger
        if prev_snapshot and prev_snapshot.get("title") and normalize_title(str(prev_snapshot["title"])) != remote_title:
            changes.append(f"Upstream title changed: '{prev_snapshot.get('title')}' -> '{remote.get('title')}'")

    # Compare against prior snapshot for new revisions
    new_revision = False
    if prev_snapshot:
        if remote.get("revision") and prev_snapshot.get("revision") and remote["revision"] != prev_snapshot["revision"]:
            new_revision = True
            changes.append(f"Upstream revision updated: {prev_snapshot['revision']} -> {remote['revision']}")
        if remote.get("license") and prev_snapshot.get("license") and remote["license"] != prev_snapshot["license"]:
            changes.append(f"Upstream license changed: {prev_snapshot['license']} -> {remote['license']}")

    if any("differs" in c or "unavailable" in c or "restricted" in c or "disabled" in c or "changed" in c for c in changes):
        outcome = DRIFT_CONFIRMED_CHANGE
    elif new_revision:
        outcome = DRIFT_NEW_REVISION
    elif prev_snapshot is None:
        outcome = DRIFT_INITIAL_OBSERVATION
    else:
        outcome = DRIFT_NO_CHANGE

    return {
        **base,
        "outcome": outcome,
        "changes": changes,
        "remote_snapshot": remote,
        "error": None,
    }


def run_metadata_drift_scan(
    datasets_dir: Path,
    state_path: Path,
    batch_size: int = DEFAULT_BATCH_SIZE,
    max_runtime_seconds: float = DEFAULT_MAX_RUNTIME,
    concurrency: int = DEFAULT_CONCURRENCY,
    opener: urllib.request.OpenerDirector | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run a bounded rotating metadata drift scan and return (report, updated_state)."""
    start_time = time.monotonic()
    now_iso = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    targets = extract_provider_targets(datasets_dir)
    state = load_drift_state(state_path)
    batch, next_cursor = select_rotating_batch(targets, state, batch_size=batch_size)

    safe_opener = opener or build_safe_opener()
    rate_limiter = HostRateLimiter(delay_seconds=0.3)
    workers = max(1, min(concurrency, len(batch) or 1))
    results_map: dict[tuple[str, str, str], dict[str, Any]] = {}

    if batch:
        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {}
            for t in batch:
                if (time.monotonic() - start_time) > max_runtime_seconds:
                    break
                key_str = f"{t['dataset_id']}::{t['provider']}::{t['provider_id']}"
                prev_rec = state.get("records", {}).get(key_str, {}).get("snapshot")
                futures[
                    executor.submit(check_target_drift, t, prev_rec, safe_opener, rate_limiter)
                ] = (t["dataset_id"], t["provider"], t["provider_id"])

            for fut in as_completed(futures):
                k = futures[fut]
                try:
                    results_map[k] = fut.result()
                except Exception as exc:
                    results_map[k] = {
                        "dataset_id": k[0],
                        "provider": k[1],
                        "provider_id": k[2],
                        "outcome": DRIFT_INCONCLUSIVE,
                        "changes": [],
                        "error": str(exc),
                        "checked_at": now_iso,
                    }

    ordered_results = [
        results_map.get(
            (t["dataset_id"], t["provider"], t["provider_id"]),
            {
                "dataset_id": t["dataset_id"],
                "provider": t["provider"],
                "provider_id": t["provider_id"],
                "outcome": DRIFT_INCONCLUSIVE,
                "changes": [],
                "error": "Skipped due to runtime budget",
                "checked_at": now_iso,
            },
        )
        for t in batch
    ]

    # Update persistent state (preserve prior unresolved findings on transient failures)
    new_records = dict(state.get("records", {}))
    summary: dict[str, int] = {}
    for res in ordered_results:
        o = res["outcome"]
        summary[o] = summary.get(o, 0) + 1
        key_str = f"{res['dataset_id']}::{res['provider']}::{res['provider_id']}"
        prev_entry = new_records.get(key_str, {})
        prev_outcome = prev_entry.get("last_outcome")
        is_transient = o in (DRIFT_TEMP_UNAVAILABLE, DRIFT_RATE_LIMITED, DRIFT_INCONCLUSIVE)
        effective_outcome = (
            prev_outcome
            if is_transient and prev_outcome in (DRIFT_CONFIRMED_CHANGE, DRIFT_NEW_REVISION)
            else o
        )
        effective_changes = (
            prev_entry.get("changes", [])
            if is_transient and prev_outcome in (DRIFT_CONFIRMED_CHANGE, DRIFT_NEW_REVISION)
            else res.get("changes", [])
        )
        new_records[key_str] = {
            "dataset_id": res["dataset_id"],
            "provider": res["provider"],
            "provider_id": res["provider_id"],
            "last_checked_at": res.get("checked_at", now_iso),
            "last_probe_outcome": o,
            "last_outcome": effective_outcome,
            "changes": effective_changes,
            "snapshot": res.get("remote_snapshot") or prev_entry.get("snapshot"),
        }

    updated_state = {
        "version": "1.0",
        "last_run_at": now_iso,
        "cursor_index": next_cursor,
        "total_targets": len(targets),
        "records": new_records,
    }

    report = {
        "schema_version": "1.0",
        "scan_timestamp": now_iso,
        "total_provider_targets": len(targets),
        "batch_size_requested": batch_size,
        "batch_checked": len(ordered_results),
        "cursor_start": int(state.get("cursor_index", 0)) % len(targets) if targets else 0,
        "cursor_next": next_cursor,
        "summary": summary,
        "results": ordered_results,
        "elapsed_ms": int((time.monotonic() - start_time) * 1000),
    }
    return report, updated_state


def render_drift_markdown(report: dict[str, Any]) -> str:
    """Render concise Markdown summary for step summaries and artifacts."""
    lines = [
        "## OpenDatasets Metadata Drift Scan Summary",
        "",
        f"- **Scan Timestamp:** `{report.get('scan_timestamp')}`",
        f"- **Provider Targets in Catalog:** `{report.get('total_provider_targets')}`",
        f"- **Batch Checked:** `{report.get('batch_checked')}` (cursor `{report.get('cursor_start')}` -> `{report.get('cursor_next')}`)",
        f"- **Summary Counts:** `{json.dumps(report.get('summary', {}), sort_keys=True)}`",
        f"- **Elapsed:** `{report.get('elapsed_ms')} ms`",
    ]
    drift_items = [
        r for r in report.get("results", [])
        if r.get("outcome") in (DRIFT_CONFIRMED_CHANGE, DRIFT_NEW_REVISION)
    ]
    if drift_items:
        lines.extend(["", f"### Detected Drift & New Revisions ({len(drift_items)})"])
        for item in drift_items[:30]:
            lines.append(
                f"- `{item['dataset_id']}` ({item['provider']}:{item['provider_id']}) — **{item['outcome']}**: {'; '.join(item.get('changes', []))}"
            )
    return "\n".join(lines) + "\n"


MAX_DRIFT_ARTIFACT_BYTES = 2 * 1024 * 1024


def validate_drift_artifacts(state_path: Path, report_path: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    """Validate untrusted drift state and report JSON before privileged persistence/reporting."""
    for p in (state_path, report_path):
        if not p.is_file():
            raise ValueError(f"Required drift artifact missing: {p}")
        if p.is_symlink():
            raise ValueError(f"Symlink rejected in drift artifacts: {p}")
        if p.stat().st_size > MAX_DRIFT_ARTIFACT_BYTES:
            raise ValueError(f"Drift artifact {p.name} exceeds {MAX_DRIFT_ARTIFACT_BYTES} bytes.")

    state_data = json.loads(state_path.read_text(encoding="utf-8"))
    report_data = json.loads(report_path.read_text(encoding="utf-8"))

    if not isinstance(state_data, dict) or state_data.get("version") != "1.0" or not isinstance(
        state_data.get("records"), dict
    ):
        raise ValueError("Invalid drift-state.json schema.")
    if isinstance(state_data.get("cursor_index"), bool) or not isinstance(state_data.get("cursor_index"), int):
        raise ValueError("Invalid cursor_index in drift-state.json.")

    if not isinstance(report_data, dict) or report_data.get("schema_version") != "1.0" or not isinstance(
        report_data.get("results"), list
    ):
        raise ValueError("Invalid metadata-drift-report.json schema.")

    return state_data, report_data


def merge_drift_states(remote_state: dict[str, Any], local_state: dict[str, Any]) -> dict[str, Any]:
    """Reconcile remote and local drift states monotonically without losing history."""
    remote_recs = remote_state.get("records") if isinstance(remote_state.get("records"), dict) else {}
    local_recs = local_state.get("records") if isinstance(local_state.get("records"), dict) else {}
    merged_recs: dict[str, Any] = dict(remote_recs)

    for key, l_rec in local_recs.items():
        if key not in merged_recs:
            merged_recs[key] = l_rec
            continue
        r_rec = merged_recs[key]
        l_ts = str(l_rec.get("last_checked_at") or "")
        r_ts = str(r_rec.get("last_checked_at") or "")
        if l_ts >= r_ts:
            merged_recs[key] = l_rec

    r_run = str(remote_state.get("last_run_at") or "")
    l_run = str(local_state.get("last_run_at") or "")
    use_local_cursor = l_run >= r_run

    return {
        "version": "1.0",
        "last_run_at": l_run if use_local_cursor else r_run,
        "cursor_index": int(local_state.get("cursor_index", 0) if use_local_cursor else remote_state.get("cursor_index", 0)),
        "total_targets": int(local_state.get("total_targets") or remote_state.get("total_targets") or 0),
        "records": merged_recs,
    }


def sync_drift_state_pull(state_branch: str, state_file: Path, repo_root: Path) -> bool:
    """Safely pull drift-state.json from shared monitoring-state branch without modifying worktree."""
    state_file.parent.mkdir(parents=True, exist_ok=True)
    ls_res = subprocess.run(
        ["git", "ls-remote", "--exit-code", "--heads", "origin", state_branch],
        cwd=repo_root,
        capture_output=True,
        text=True,
    )
    if ls_res.returncode == 2:
        return False  # Branch does not exist yet
    if ls_res.returncode != 0:
        raise RuntimeError(f"Failed to query remote branch '{state_branch}': {ls_res.stderr.strip()}")

    subprocess.run(
        ["git", "fetch", "origin", state_branch, "--depth=1"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    cat_res = subprocess.run(
        ["git", "cat-file", "-e", f"origin/{state_branch}:drift-state.json"],
        cwd=repo_root,
        capture_output=True,
    )
    if cat_res.returncode != 0:
        return False

    show_res = subprocess.run(
        ["git", "show", f"origin/{state_branch}:drift-state.json"],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(show_res.stdout)
    if not isinstance(parsed, dict) or not isinstance(parsed.get("records"), dict):
        raise RuntimeError("Remote drift-state.json is malformed; refusing to overwrite or reset.")
    state_file.write_text(show_res.stdout, encoding="utf-8")
    return True


def sync_drift_state_push(state_branch: str, state_file: Path, repo_root: Path, max_retries: int = 3) -> bool:
    """Push drift-state.json to shared monitoring-state branch preserving unrelated files (never force-push)."""
    if not state_file.is_file():
        raise FileNotFoundError(f"State file does not exist: {state_file}")

    local_state = json.loads(state_file.read_text(encoding="utf-8"))

    for attempt in range(1, max_retries + 1):
        with tempfile.TemporaryDirectory() as tmp_wt:
            wt_path = Path(tmp_wt) / "wt"
            ls_res = subprocess.run(
                ["git", "ls-remote", "--exit-code", "--heads", "origin", state_branch],
                cwd=repo_root,
                capture_output=True,
                text=True,
            )
            branch_exists = ls_res.returncode == 0
            if ls_res.returncode not in (0, 2):
                raise RuntimeError(f"Failed to inspect remote branch '{state_branch}': {ls_res.stderr.strip()}")

            if branch_exists:
                subprocess.run(
                    ["git", "fetch", "origin", state_branch, "--depth=1"],
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                subprocess.run(
                    ["git", "worktree", "add", "--detach", str(wt_path), f"origin/{state_branch}"],
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    check=True,
                )
            else:
                subprocess.run(
                    ["git", "worktree", "add", "--orphan", "-b", state_branch, str(wt_path)],
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    check=True,
                )

            try:
                target_file = wt_path / "drift-state.json"
                merged = local_state
                if target_file.is_file():
                    remote_state = json.loads(target_file.read_text(encoding="utf-8"))
                    merged = merge_drift_states(remote_state, local_state)

                target_file.write_text(json.dumps(merged, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
                subprocess.run(["git", "add", "drift-state.json"], cwd=wt_path, capture_output=True, check=True)
                diff_res = subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=wt_path)
                if diff_res.returncode == 0:
                    return True

                subprocess.run(
                    ["git", "commit", "-m", "chore(drift): update metadata drift state [skip ci]"],
                    cwd=wt_path,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                push_target = f"HEAD:refs/heads/{state_branch}" if branch_exists else f"{state_branch}:refs/heads/{state_branch}"
                push_res = subprocess.run(
                    ["git", "push", "origin", push_target],
                    cwd=wt_path,
                    capture_output=True,
                    text=True,
                )
                if push_res.returncode == 0:
                    return True
                if attempt == max_retries:
                    raise RuntimeError(
                        f"Failed to push drift-state.json to '{state_branch}' after {max_retries} attempts: {push_res.stderr.strip()}"
                    )
            finally:
                subprocess.run(["git", "worktree", "remove", "--force", str(wt_path)], cwd=repo_root, capture_output=True)
                shutil.rmtree(wt_path, ignore_errors=True)

    return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Detect metadata drift for Hugging Face and Zenodo datasets")
    parser.add_argument("--datasets-dir", type=Path, default=REPO_ROOT / "data" / "datasets")
    parser.add_argument("--state-file", type=Path, default=Path("drift-state.json"))
    parser.add_argument("--output-dir", type=Path, default=Path(os.environ.get("RUNNER_TEMP", "/tmp")) / "drift-reports")
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--max-runtime", type=float, default=DEFAULT_MAX_RUNTIME)
    parser.add_argument("--summary-file", type=Path, default=None)
    parser.add_argument("--sync-branch-pull", action="store_true")
    parser.add_argument("--sync-branch-push", action="store_true")
    parser.add_argument("--state-branch", type=str, default="monitoring-state")
    parser.add_argument("--validate-report", type=Path, default=None)
    args = parser.parse_args(argv)

    if args.sync_branch_pull:
        pulled = sync_drift_state_pull(args.state_branch, args.state_file, REPO_ROOT)
        print(f"[METADATA DRIFT] sync_branch_pull={pulled}")
        return 0

    if args.sync_branch_push:
        if args.validate_report is not None:
            validate_drift_artifacts(args.state_file, args.validate_report)
        ok = sync_drift_state_push(args.state_branch, args.state_file, REPO_ROOT)
        print(f"[METADATA DRIFT] sync_branch_push={ok}")
        return 0 if ok else 1

    report, updated_state = run_metadata_drift_scan(
        datasets_dir=args.datasets_dir,
        state_path=args.state_file,
        batch_size=args.batch_size,
        max_runtime_seconds=args.max_runtime,
    )

    args.state_file.parent.mkdir(parents=True, exist_ok=True)
    args.state_file.write_text(json.dumps(updated_state, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    args.output_dir.mkdir(parents=True, exist_ok=True)
    (args.output_dir / "metadata-drift-report.json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    md = render_drift_markdown(report)
    (args.output_dir / "metadata-drift-summary.md").write_text(md, encoding="utf-8")

    if args.summary_file:
        with open(args.summary_file, "a", encoding="utf-8") as fp:
            fp.write(md + "\n")

    print(f"[METADATA DRIFT] checked={report['batch_checked']} summary={report['summary']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
