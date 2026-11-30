"""Regression tests for scripts/detect_metadata_drift.py and scripts/publish_drift_issue.py."""

from __future__ import annotations

import json
import socket
import urllib.error
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from scripts.detect_metadata_drift import (
    DRIFT_CONFIRMED_CHANGE,
    DRIFT_INITIAL_OBSERVATION,
    DRIFT_NEW_REVISION,
    DRIFT_NO_CHANGE,
    DRIFT_RATE_LIMITED,
    DRIFT_TEMP_UNAVAILABLE,
    merge_drift_states,
    run_metadata_drift_scan,
)
from scripts.publish_drift_issue import DRIFT_ISSUE_MARKER, build_rolling_issue_body, publish_rolling_drift_issue


class _FakeResp:
    def __init__(self, status: int, payload: dict):
        self.status = status
        self._buf = BytesIO(json.dumps(payload).encode("utf-8"))

    def getcode(self) -> int:
        return self.status

    def read(self, n: int = -1) -> bytes:
        return self._buf.read(n)

    def __enter__(self) -> _FakeResp:
        return self

    def __exit__(self, *args) -> None:
        return None


class _FakeOpener:
    def __init__(self, routes: dict):
        self.routes = routes

    def open(self, req, timeout=8.0):
        for key, val in self.routes.items():
            if key in req.full_url:
                status, payload = val
                if status >= 400:
                    raise urllib.error.HTTPError(req.full_url, status, "err", {}, None)
                return _FakeResp(status, payload)
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)


def _mock_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def _write_ds(ds_dir: Path, did: str, url: str, spdx: str = "MIT") -> None:
    rec = {
        "id": did,
        "name": f"Dataset {did}",
        "homepage_url": url,
        "license": {"status": "verified_open", "name": spdx, "spdx_id": spdx},
        "source_references": [{"title": "Home", "url": url, "type": "official_website"}],
    }
    (ds_dir / f"{did}.json").write_text(json.dumps(rec), encoding="utf-8")


def test_drift_rotation_revision_license_and_failures(tmp_path: Path) -> None:
    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    _write_ds(ds_dir, "hf-one", "https://huggingface.co/datasets/org/one", "MIT")
    _write_ds(ds_dir, "zen-two", "https://zenodo.org/records/222", "CC-BY-4.0")
    _write_ds(ds_dir, "hf-three", "https://huggingface.co/datasets/org/three", "MIT")
    state_file = tmp_path / "drift-state.json"

    # Seed initial snapshot for hf-one so we can detect new revision
    state_file.write_text(
        json.dumps(
            {
                "version": "1.0",
                "cursor_index": 0,
                "records": {
                    "hf-one::huggingface::org/one": {
                        "dataset_id": "hf-one",
                        "provider": "huggingface",
                        "provider_id": "org/one",
                        "last_outcome": DRIFT_NO_CHANGE,
                        "snapshot": {"revision": "rev1", "license": "mit", "title": "Dataset hf-one"},
                    }
                },
            }
        )
    )

    opener = _FakeOpener(
        {
            "huggingface.co/api/datasets/org/one": (
                200,
                {"sha": "rev2", "cardData": {"license": "mit", "pretty_name": "Dataset hf-one"}},
            ),
            "zenodo.org/api/records/222": (
                200,
                {"revision": 1, "metadata": {"title": "Dataset zen-two", "license": {"id": "CC-BY-NC-4.0"}}},
            ),
            "huggingface.co/api/datasets/org/three": (503, {}),
        }
    )

    # Batch 1: size 2 -> checks hf-one (new_revision) and hf-three (temp_unavailable), cursor moves 0 -> 2
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        rep1, st1 = run_metadata_drift_scan(ds_dir, state_file, batch_size=2, opener=opener)
    assert rep1["batch_checked"] == 2
    assert rep1["cursor_next"] == 2
    outcomes1 = {r["dataset_id"]: r["outcome"] for r in rep1["results"]}
    assert outcomes1["hf-one"] == DRIFT_NEW_REVISION
    assert outcomes1["hf-three"] == DRIFT_TEMP_UNAVAILABLE

    # Save state and run Batch 2: checks zen-two (confirmed_change license mismatch)
    state_file.write_text(json.dumps(st1))
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        rep2, st2 = run_metadata_drift_scan(ds_dir, state_file, batch_size=1, opener=opener)
    assert rep2["results"][0]["dataset_id"] == "zen-two"
    assert rep2["results"][0]["outcome"] == DRIFT_CONFIRMED_CHANGE
    assert rep2["cursor_next"] == 0

    # Rate-limited check
    state_file.write_text(json.dumps(st2))
    opener_rl = _FakeOpener({"huggingface.co/api/datasets/org/one": (429, {})})
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        rep_rl, _ = run_metadata_drift_scan(ds_dir, state_file, batch_size=1, opener=opener_rl)
    assert rep_rl["results"][0]["outcome"] == DRIFT_RATE_LIMITED


def test_rolling_drift_issue_update_and_sanitization() -> None:
    report = {
        "scan_timestamp": "2026-11-30T04:00:00Z",
        "total_provider_targets": 10,
        "batch_checked": 2,
        "cursor_start": 0,
        "cursor_next": 2,
        "results": [
            {
                "dataset_id": "zen-two",
                "provider": "zenodo",
                "provider_id": "222",
                "outcome": DRIFT_CONFIRMED_CHANGE,
                "changes": ["License differs @attacker <script>bad()</script>"],
            }
        ],
    }
    state = {"records": {"zen-two::zenodo::222": {"dataset_id": "zen-two", "last_outcome": DRIFT_CONFIRMED_CHANGE}}}
    body = build_rolling_issue_body(report, state)
    assert DRIFT_ISSUE_MARKER in body
    assert "<script>" not in body
    assert "@attacker" not in body

    calls = []

    def fake_api(method, url, token, payload):
        calls.append((method, url))
        if method == "GET":
            return 200, [{"number": 77, "body": f"{DRIFT_ISSUE_MARKER}\nold", "user": {"login": "github-actions[bot]"}}]
        if method == "PATCH":
            return 200, {"number": 77}
        return 404, {}

    res = publish_rolling_drift_issue("VisionX25/OpenDatasets", report, state, "tok", api_fn=fake_api)
    assert res == {"action": "updated", "issue_number": 77}
    assert any(m == "PATCH" for m, _ in calls)
    assert not any(m == "POST" for m, _ in calls)


def test_initial_observation_transient_preservation_and_state_merge(tmp_path: Path) -> None:
    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()
    _write_ds(ds_dir, "hf-new", "https://huggingface.co/datasets/org/new", "MIT")
    state_file = tmp_path / "drift-state.json"

    opener_ok = _FakeOpener(
        {"huggingface.co/api/datasets/org/new": (200, {"sha": "rev1", "cardData": {"license": "mit"}})}
    )
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        rep_init, st_init = run_metadata_drift_scan(ds_dir, state_file, batch_size=1, opener=opener_ok)
    assert rep_init["results"][0]["outcome"] == DRIFT_INITIAL_OBSERVATION

    # Seed an unresolved confirmed_change and ensure a 503 transient failure does NOT clear it
    st_init["records"]["hf-new::huggingface::org/new"]["last_outcome"] = DRIFT_CONFIRMED_CHANGE
    st_init["records"]["hf-new::huggingface::org/new"]["changes"] = ["License differs"]
    state_file.write_text(json.dumps(st_init))

    opener_503 = _FakeOpener({"huggingface.co/api/datasets/org/new": (503, {})})
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        rep_fail, st_fail = run_metadata_drift_scan(ds_dir, state_file, batch_size=1, opener=opener_503)
    assert rep_fail["results"][0]["outcome"] == DRIFT_TEMP_UNAVAILABLE
    assert st_fail["records"]["hf-new::huggingface::org/new"]["last_outcome"] == DRIFT_CONFIRMED_CHANGE
    assert st_fail["records"]["hf-new::huggingface::org/new"]["last_probe_outcome"] == DRIFT_TEMP_UNAVAILABLE

    # Concurrent monitoring-state merge preserves newer entries from both sides
    remote = {"version": "1.0", "last_run_at": "2026-11-30T01:00:00Z", "cursor_index": 1, "records": {"a": {"last_checked_at": "2026-11-30T01:00:00Z"}}}
    local = {"version": "1.0", "last_run_at": "2026-11-30T02:00:00Z", "cursor_index": 2, "records": {"b": {"last_checked_at": "2026-11-30T02:00:00Z"}}}
    merged = merge_drift_states(remote, local)
    assert set(merged["records"].keys()) == {"a", "b"}
    assert merged["cursor_index"] == 2
