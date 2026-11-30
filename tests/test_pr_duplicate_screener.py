"""Regression tests for scripts/pr_duplicate_screener.py."""

from __future__ import annotations

from scripts.audit_semantic_duplicates import audit_catalog_semantic_duplicates
from scripts.pr_duplicate_screener import screen_incremental_duplicates


def _rec(did: str, name: str, slug: str | None = None, url: str = "", doi: str = "", extra_url: str = "") -> dict:
    r = {
        "id": did,
        "slug": slug or did,
        "name": name,
        "homepage_url": url or f"https://example.org/{did}",
        "source_references": [{"title": "Src", "url": extra_url or url or f"https://example.org/{did}", "type": "official_website"}],
    }
    if doi:
        r["citation"] = {"doi": doi}
    return r


def test_incremental_equivalence_with_brute_force_reference() -> None:
    catalog = [
        _rec("unchanged-a", "Unchanged Alpha Dataset"),
        _rec("unchanged-b", "Unchanged Alpha Dataset"),  # Unchanged-to-unchanged duplicate should NOT be evaluated
        _rec("existing-base", "Abcdefghij Benchmark", url="https://github.com/org/repo-one", doi="10.1000/xyz"),
        _rec("existing-subset", "ImageNet", url="https://image-net.org/"),
        _rec("existing-v1", "SQuAD v1.1", url="https://rajpurkar.github.io/SQuAD-explorer/"),
        # Affected records:
        _rec("new-fuzzy", "Xbcdefghij Benchmark"),  # Fuzzy-only match with existing-base
        _rec("new-doi", "Completely Different Title", doi="10.1000/xyz"),  # DOI match with existing-base
        _rec("new-repo", "Another Name", url="https://github.com/org/repo-one"),  # Repo match
        _rec("new-arch", "Zenodo Twin", extra_url="https://zenodo.org/records/999888"),
        _rec("new-arch-2", "Zenodo Twin Two", extra_url="https://zenodo.org/records/999888"),  # Archive match between new records
        _rec("new-subset", "ImageNet-1K", url="https://image-net.org/"),  # Legitimate subset
        _rec("new-v2", "SQuAD v2.0", url="https://rajpurkar.github.io/SQuAD-explorer/"),  # Legitimate version
    ]
    affected_ids = {"new-fuzzy", "new-doi", "new-repo", "new-arch", "new-arch-2", "new-subset", "new-v2"}

    ref = audit_catalog_semantic_duplicates(catalog, reference_mode=True)
    ref_affected_pairs = [
        m for m in ref["candidate_pairs"]
        if m["dataset_a"]["id"] in affected_ids or m["dataset_b"]["id"] in affected_ids
    ]

    inc = screen_incremental_duplicates(catalog, affected_ids)
    assert inc["matches"] == ref_affected_pairs

    # Ensure unchanged-a <-> unchanged-b was NOT included
    pair_ids = {m["pair_id"] for m in inc["matches"]}
    assert "unchanged-a__unchanged-b" not in pair_ids


def test_exact_id_and_slug_collisions_and_custom_threshold() -> None:
    catalog = [
        _rec("dup-id", "Dataset One", slug="shared-slug"),
        _rec("dup-id", "Dataset Two", slug="other-slug"),
        _rec("slug-twin", "Dataset Three", slug="shared-slug"),
    ]
    inc = screen_incremental_duplicates(catalog, {"dup-id", "slug-twin"}, fuzzy_threshold=0.90)
    assert inc["matches_count"] >= 2
    assert any("Exact dataset ID" in r for m in inc["matches"] for r in m["evidence_summary"])
    assert any("Exact dataset slug" in r for m in inc["matches"] for r in m["evidence_summary"])
