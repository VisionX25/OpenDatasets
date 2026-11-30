"""Regression tests for scripts/pr_doi_validator.py."""

from __future__ import annotations

import json
import socket
import urllib.error
from io import BytesIO
from unittest.mock import patch

from scripts.pr_doi_validator import (
    DOI_CROSSREF_UNAVAILABLE,
    DOI_DATACITE_ONLY,
    DOI_INVALID_SYNTAX,
    DOI_METADATA_MISMATCH,
    DOI_NOT_FOUND,
    DOI_RATE_LIMITED,
    DOI_VALID,
    verify_single_doi,
)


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
        for prefix, val in self.routes.items():
            if prefix in req.full_url:
                if isinstance(val, Exception):
                    raise val
                status, payload = val
                if status >= 400:
                    raise urllib.error.HTTPError(req.full_url, status, "err", {}, None)
                return _FakeResp(status, payload)
        raise urllib.error.HTTPError(req.full_url, 404, "not found", {}, None)


def _mock_dns(*args, **kwargs):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]


def test_valid_crossref_doi_and_legitimate_paper_vs_dataset_title() -> None:
    opener = _FakeOpener(
        {
            "doi.org/api/handles": (200, {"responseCode": 1}),
            "api.crossref.org/works": (
                200,
                {
                    "message": {
                        "title": ["Evaluating Large Language Models Trained on Code"],
                        "author": [{"given": "Mark", "family": "Chen"}],
                        "published-print": {"date-parts": [[2021]]},
                        "publisher": "arXiv",
                        "type": "posted-content",
                    }
                },
            ),
        }
    )
    entry = {
        "dataset_id": "human-eval",
        "dataset_name": "HumanEval",
        "new_doi": "https://doi.org/10.48550/arXiv.2107.03374",
        "citation": {"paper_title": "Evaluating Large Language Models Trained on Code"},
    }
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res = verify_single_doi(entry, opener=opener)
    assert res["outcome"] == DOI_VALID
    assert res["normalized_doi"] == "10.48550/arxiv.2107.03374"


def test_valid_datacite_only_doi() -> None:
    opener = _FakeOpener(
        {
            "doi.org/api/handles": (200, {"responseCode": 1}),
            "api.crossref.org/works": (404, {}),
            "api.datacite.org/dois": (
                200,
                {
                    "data": {
                        "attributes": {
                            "titles": [{"title": "Zenodo Benchmark Archive"}],
                            "creators": [{"name": "Jane Doe"}],
                            "publicationYear": 2024,
                            "publisher": "Zenodo",
                            "types": {"resourceTypeGeneral": "Dataset"},
                        }
                    }
                },
            ),
        }
    )
    entry = {"dataset_id": "zen-ds", "dataset_name": "Zenodo Benchmark Archive", "new_doi": "10.5281/zenodo.123456"}
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res = verify_single_doi(entry, opener=opener)
    assert res["outcome"] == DOI_DATACITE_ONLY


def test_invalid_syntax_missing_and_mismatch() -> None:
    res_bad = verify_single_doi({"dataset_id": "x", "new_doi": "not-a-doi"})
    assert res_bad["outcome"] == DOI_INVALID_SYNTAX

    opener_missing = _FakeOpener(
        {
            "doi.org/api/handles": (404, {}),
            "api.crossref.org/works": (404, {}),
            "api.datacite.org/dois": (404, {}),
        }
    )
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res_miss = verify_single_doi({"dataset_id": "x", "new_doi": "10.1234/missing"}, opener=opener_missing)
    assert res_miss["outcome"] == DOI_NOT_FOUND

    opener_mismatch = _FakeOpener(
        {
            "doi.org/api/handles": (200, {"responseCode": 1}),
            "api.crossref.org/works": (200, {"message": {"title": ["Quantum Chemistry of Polymers"]}}),
        }
    )
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res_mm = verify_single_doi(
            {
                "dataset_id": "x",
                "dataset_name": "Autonomous Driving Benchmark",
                "new_doi": "10.1234/wrong",
                "citation": {"paper_title": "Autonomous Driving Vision Dataset"},
            },
            opener=opener_mismatch,
        )
    assert res_mm["outcome"] == DOI_METADATA_MISMATCH


def test_transient_crossref_unavailable_and_rate_limit() -> None:
    opener_unavail = _FakeOpener(
        {
            "doi.org/api/handles": (503, {}),
            "api.crossref.org/works": (503, {}),
            "api.datacite.org/dois": (503, {}),
        }
    )
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res_u = verify_single_doi({"dataset_id": "x", "new_doi": "10.1234/abc"}, opener=opener_unavail)
    assert res_u["outcome"] == DOI_CROSSREF_UNAVAILABLE

    opener_429 = _FakeOpener({"doi.org/api/handles": (429, {})})
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res_rl = verify_single_doi({"dataset_id": "x", "new_doi": "10.1234/abc"}, opener=opener_429)
    assert res_rl["outcome"] == DOI_RATE_LIMITED


def test_malformed_doi_json_and_budget_exhaustion() -> None:
    from scripts.pr_doi_validator import DOI_INCONCLUSIVE, verify_changed_dois

    class _MalformedOpener:
        def open(self, req, timeout=8.0):
            resp = _FakeResp(200, {})
            resp._buf = BytesIO(b"{not valid json")
            return resp

    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        res = verify_single_doi({"dataset_id": "x", "new_doi": "10.1234/abc"}, opener=_MalformedOpener())
    assert res["outcome"] == DOI_INCONCLUSIVE

    entries = [{"dataset_id": f"ds-{i}", "new_doi": f"10.1234/abc{i}"} for i in range(4)]
    with patch("socket.getaddrinfo", side_effect=_mock_dns):
        rep = verify_changed_dois(entries, opener=_MalformedOpener(), max_dois=2, max_total_requests=2)
    assert rep["budget_exhausted"] is True
    assert rep["deferred_count"] >= 2
    assert rep["summary"].get(DOI_INCONCLUSIVE, 0) >= 2
