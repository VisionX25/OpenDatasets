"""Automated test suite for Cross-Dataset Semantic Duplicate Detection Engine."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from scripts.audit_semantic_duplicates import (
    DEFAULT_DATASETS_DIR,
    audit_catalog_semantic_duplicates,
    calculate_title_fuzzy_ratio,
    calculate_token_jaccard,
    evaluate_candidate_pair,
    extract_archive_identifier,
    extract_discriminating_features,
    extract_repository_identifier,
    extract_title_aliases,
    extract_title_tokens,
    generate_candidate_pairs,
    is_generic_hosting_url,
    main,
    normalize_doi,
    normalize_title,
    normalize_url,
)


# ==============================================================================
# 1. URL Normalization & Generic Domain Identification Tests
# ==============================================================================


def test_normalize_url_canonicalization() -> None:
    """Verify safe URL canonicalization across protocols, ports, and trailing slashes."""
    assert normalize_url("https://example.com/dataset/") == "example.com/dataset"
    assert normalize_url("http://EXAMPLE.COM/dataset") == "example.com/dataset"
    assert normalize_url("https://www.example.com/path/") == "example.com/path"
    assert normalize_url("http://example.com:80/path") == "example.com/path"
    assert normalize_url("https://example.com:443/path") == "example.com/path"


def test_normalize_url_tracking_param_removal() -> None:
    """Ensure analytics tracking query parameters are safely stripped while preserving functional params."""
    tracked_url = "https://example.com/data?utm_source=twitter&utm_medium=social&ref=github&version=2"
    normalized = normalize_url(tracked_url)
    assert "utm_source" not in normalized
    assert "utm_medium" not in normalized
    assert "ref" not in normalized
    assert "version=2" in normalized


def test_normalize_url_doi_canonicalization() -> None:
    """Ensure DOI URLs are transformed into canonical doi.org/10.xxxx format."""
    assert normalize_url("https://doi.org/10.1109/CVPR.2019.00686") == "doi.org/10.1109/cvpr.2019.00686"
    assert normalize_url("http://dx.doi.org/10.1145/3219819.3219845/") == "doi.org/10.1145/3219819.3219845"


def test_is_generic_hosting_url() -> None:
    """Verify detection of generic platform roots and multi-dataset directories."""
    # Generic roots
    assert is_generic_hosting_url("https://github.com") is True
    assert is_generic_hosting_url("https://github.com/") is True
    assert is_generic_hosting_url("https://huggingface.co/datasets") is True
    assert is_generic_hosting_url("https://archive.ics.uci.edu/datasets") is True
    assert is_generic_hosting_url("https://spacenet.ai/datasets") is True
    assert is_generic_hosting_url("https://disc.gsfc.nasa.gov/datasets") is True
    assert is_generic_hosting_url("https://challenge.isic-archive.com/data") is True

    # Specific dataset endpoints
    assert is_generic_hosting_url("https://github.com/facebookresearch/covost") is False
    assert is_generic_hosting_url("https://zenodo.org/records/3819968") is False
    assert is_generic_hosting_url("https://huggingface.co/datasets/cifar10") is False
    assert is_generic_hosting_url("https://archive.ics.uci.edu/dataset/53/iris") is False


# ==============================================================================
# 2. DOI Normalization Tests
# ==============================================================================


def test_normalize_doi() -> None:
    """Verify DOI prefix stripping, lowercasing, and trailing punctuation cleanup."""
    assert normalize_doi("10.1109/ICASSP40776.2020.9052990") == "10.1109/icassp40776.2020.9052990"
    assert normalize_doi("https://doi.org/10.1007/978-3-031-72658-3_13") == "10.1007/978-3-031-72658-3_13"
    assert normalize_doi("doi: 10.21437/Interspeech.2021-2027.") == "10.21437/interspeech.2021-2027"
    assert normalize_doi("http://dx.doi.org/10.22489/CinC.2020.236)") == "10.22489/cinc.2020.236"
    assert normalize_doi("") == ""


# ==============================================================================
# 3. Title Normalization, Tokenization, and Alias Extraction Tests
# ==============================================================================


def test_normalize_title() -> None:
    """Verify title normalization removes punctuation and lowercases."""
    assert normalize_title("Clotho: An Audio Captioning Dataset (v2.1)") == "clotho an audio captioning dataset v21"
    assert normalize_title("Argoverse 2 — Sensor Dataset") == "argoverse 2  sensor dataset"


def test_extract_title_tokens() -> None:
    """Ensure stop words are filtered out from title tokens."""
    tokens = extract_title_tokens("Clotho: An Audio Captioning Dataset for Benchmark")
    assert "clotho" in tokens
    assert "audio" in tokens
    assert "captioning" in tokens
    assert "dataset" not in tokens
    assert "benchmark" not in tokens
    assert "for" not in tokens
    assert "an" not in tokens


def test_extract_title_aliases() -> None:
    """Verify extraction of acronyms and aliases from titles and tags."""
    # Prefix before colon
    aliases_gqa = extract_title_aliases("GQA: A New Dataset for Real-World Visual Reasoning")
    assert "gqa" in aliases_gqa

    # Prefix before em-dash
    aliases_a2d2 = extract_title_aliases("A2D2 — Audi Autonomous Driving Dataset")
    assert "a2d2" in aliases_a2d2

    # Parenthetical acronym
    aliases_ghcn = extract_title_aliases("Global Historical Climatology Network daily (GHCNd)")
    assert "ghcnd" in aliases_ghcn

    # Tag-derived alias
    aliases_with_tags = extract_title_aliases("Sample Benchmark", tags=["mnist", "vision"])
    assert "mnist" in aliases_with_tags


# ==============================================================================
# 4. Repository & Archive Identifier Extraction Tests
# ==============================================================================


def test_extract_repository_identifier() -> None:
    """Verify canonical GitHub / GitLab repository parsing."""
    assert extract_repository_identifier("https://github.com/audio-captioning/clotho-dataset.git") == "github:audio-captioning/clotho-dataset"
    assert extract_repository_identifier("https://github.com/SharifMAbdullah/breaking-the-silence") == "github:sharifmabdullah/breaking-the-silence"
    assert extract_repository_identifier("https://example.com/not-a-repo") is None


def test_extract_archive_identifier() -> None:
    """Verify Zenodo and Hugging Face archive identifier parsing."""
    assert extract_archive_identifier("https://zenodo.org/records/3819968") == "zenodo:3819968"
    assert extract_archive_identifier("https://zenodo.org/record/1234567") == "zenodo:1234567"
    assert extract_archive_identifier("https://huggingface.co/datasets/nyu-mll/glue") == "hf:nyu-mll/glue"
    assert extract_archive_identifier("https://example.com/not-an-archive") is None


# ==============================================================================
# 5. Discriminating Feature Detection Tests
# ==============================================================================


def test_extract_discriminating_features() -> None:
    """Ensure versions, class counts, and sensor modalities are detected as discriminating."""
    rec_cifar10 = {"id": "cifar-10", "name": "CIFAR-10", "modalities": ["vision"]}
    rec_cifar100 = {"id": "cifar-100", "name": "CIFAR-100", "modalities": ["vision"]}
    disc_cifar = extract_discriminating_features(rec_cifar10, rec_cifar100)
    assert "10" in disc_cifar
    assert "100" in disc_cifar

    rec_v1 = {"id": "kolektorsdd", "name": "KolektorSDD: Kolektor Surface-Defect Dataset", "modalities": ["vision"]}
    rec_v2 = {"id": "kolektorsdd2", "name": "KolektorSDD2: Kolektor Surface-Defect Dataset 2", "modalities": ["vision"]}
    disc_ver = extract_discriminating_features(rec_v1, rec_v2)
    assert "2" in disc_ver

    rec_mimic3 = {"id": "mimic-iii", "name": "MIMIC-III Medical Information Mart III", "modalities": ["tabular"]}
    rec_mimic4 = {"id": "mimic-iv", "name": "MIMIC-IV Medical Information Mart IV", "modalities": ["tabular"]}
    disc_mimic = extract_discriminating_features(rec_mimic3, rec_mimic4)
    assert "iii" in disc_mimic
    assert "iv" in disc_mimic


# ==============================================================================
# 6. High-Confidence Detection Tests
# ==============================================================================


def test_high_confidence_exact_duplicate_detection() -> None:
    """Verify that identical records without discriminating factors are flagged as high confidence."""
    ds_orig = {
        "id": "synthetic-benchmark",
        "slug": "synthetic-benchmark",
        "name": "Synthetic Benchmark for Object Detection",
        "homepage_url": "https://example.org/synthetic-bench",
        "publisher": {"name": "Vision AI Lab", "type": "academic"},
        "modalities": ["vision"],
        "tasks": ["object-detection"],
    }
    ds_dup = {
        "id": "synthetic-benchmark-copy",
        "slug": "synthetic-benchmark-copy",
        "name": "Synthetic Benchmark for Object Detection",
        "homepage_url": "https://example.org/synthetic-bench",
        "publisher": {"name": "Vision AI Lab", "type": "academic"},
        "modalities": ["vision"],
        "tasks": ["object-detection"],
    }

    match = evaluate_candidate_pair(ds_orig, ds_dup)
    assert match is not None
    assert match.confidence == "high"
    assert match.recommended_action == "deprecate_or_merge_duplicate"


def test_high_confidence_id_slug_collision() -> None:
    """Verify that an exact ID or slug collision triggers high confidence."""
    ds_a = {"id": "collision-id", "slug": "slug-a", "name": "Dataset Alpha", "publisher": {"name": "Lab A"}}
    ds_b = {"id": "collision-id", "slug": "slug-b", "name": "Dataset Beta", "publisher": {"name": "Lab B"}}
    match = evaluate_candidate_pair(ds_a, ds_b)
    assert match is not None
    assert match.confidence == "high"


# ==============================================================================
# 7. Medium-Confidence Safeguard Tests (Subsets, Versions, Suite Publications)
# ==============================================================================


def test_different_dataset_versions_downgraded_to_medium() -> None:
    """Verify that different version numbers prevent premature high-confidence duplicate flagging."""
    ds_v1 = {
        "id": "challenge-2018",
        "name": "Medical Imaging Challenge 2018",
        "homepage_url": "https://challenge.example.org",
        "publisher": {"name": "Challenge Consortium", "type": "academic"},
        "modalities": ["vision"],
        "tasks": ["image-classification"],
    }
    ds_v2 = {
        "id": "challenge-2019",
        "name": "Medical Imaging Challenge 2019",
        "homepage_url": "https://challenge.example.org",
        "publisher": {"name": "Challenge Consortium", "type": "academic"},
        "modalities": ["vision"],
        "tasks": ["image-classification"],
    }

    match = evaluate_candidate_pair(ds_v1, ds_v2)
    assert match is not None
    assert match.confidence == "medium"
    assert "distinct_benchmark_subsets_under_shared_project_umbrella" in match.potential_false_positive_reasons


def test_dataset_subsets_under_shared_umbrella_homepage() -> None:
    """Verify that benchmark tracks sharing a homepage are medium confidence."""
    ds_lidar = {
        "id": "autonomous-lidar",
        "name": "Autonomous Driving LiDAR Dataset",
        "homepage_url": "https://driving.example.org/suite",
        "publisher": {"name": "Autonomous Lab", "type": "industry"},
        "modalities": ["sensor"],
        "tasks": ["3d-object-detection"],
    }
    ds_sensor = {
        "id": "autonomous-sensor",
        "name": "Autonomous Driving Sensor Dataset",
        "homepage_url": "https://driving.example.org/suite",
        "publisher": {"name": "Autonomous Lab", "type": "industry"},
        "modalities": ["sensor", "vision"],
        "tasks": ["tracking"],
    }

    match = evaluate_candidate_pair(ds_lidar, ds_sensor)
    assert match is not None
    assert match.confidence == "medium"
    assert match.recommended_action == "maintain_as_distinct_with_cross_reference"


def test_shared_research_paper_doi() -> None:
    """Verify that datasets sharing a research paper DOI are not classified as high confidence."""
    ds_maps = {
        "id": "crop-maps",
        "name": "Global Crop Landcover Maps",
        "citation": {"doi": "10.5194/essd-15-5491-2023"},
        "publisher": {"name": "Earth Observation Lab", "type": "government"},
        "modalities": ["tabular"],
    }
    ds_points = {
        "id": "crop-reference-data",
        "name": "Global Crop In-Situ Reference Points",
        "citation": {"doi": "10.5194/essd-15-5491-2023"},
        "publisher": {"name": "Earth Observation Lab", "type": "government"},
        "modalities": ["tabular"],
    }

    match = evaluate_candidate_pair(ds_maps, ds_points)
    assert match is not None
    assert match.confidence == "medium"
    assert "shared_foundational_or_benchmark_suite_publication" in match.potential_false_positive_reasons


# ==============================================================================
# 8. Low-Confidence & False-Positive Prevention Tests
# ==============================================================================


def test_cross_institution_lexical_similarity_is_low_confidence() -> None:
    """Verify that lexical phrasing overlap across independent institutions is low confidence."""
    ds_a = {
        "id": "lab-a-intrusion",
        "name": "CIC Network Intrusion Detection Dataset",
        "publisher": {"name": "University A", "type": "academic"},
        "modalities": ["tabular"],
    }
    ds_b = {
        "id": "lab-b-intrusion",
        "name": "UNSW Network Intrusion Detection Dataset",
        "publisher": {"name": "University B", "type": "academic"},
        "modalities": ["tabular"],
    }

    match = evaluate_candidate_pair(ds_a, ds_b)
    assert match is not None
    assert match.confidence == "low"
    assert "cross_institution_lexical_similarity" in match.potential_false_positive_reasons


def test_generic_portal_url_does_not_trigger_url_match() -> None:
    """Ensure two datasets sharing a generic portal URL are not flagged for matching homepages."""
    ds_a = {
        "id": "spacenet-task-a",
        "name": "SpaceNet Building Footprints",
        "homepage_url": "https://spacenet.ai/datasets",
        "publisher": {"name": "SpaceNet Consortium", "type": "community"},
        "modalities": ["vision"],
    }
    ds_b = {
        "id": "spacenet-task-b",
        "name": "SpaceNet Road Networks",
        "homepage_url": "https://spacenet.ai/datasets",
        "publisher": {"name": "SpaceNet Consortium", "type": "community"},
        "modalities": ["vision"],
    }

    match = evaluate_candidate_pair(ds_a, ds_b)
    # Since homepage is generic, canonical_homepage_match must be False
    if match:
        assert match.matching_signals["canonical_homepage_match"] is False


# ==============================================================================
# 9. Lossless Candidate Blocking & Equivalence Tests
# ==============================================================================


def test_generate_candidate_pairs_logic() -> None:
    """Verify inverted-index candidate generation across IDs, titles, tokens, URLs, DOIs, and repos."""
    ds_list = [
        {"id": "cifar-10", "name": "CIFAR-10 Benchmark", "slug": "cifar-10"},
        {"id": "cifar-100", "name": "CIFAR-100 Benchmark", "slug": "cifar-100"},
        {"id": "iris-flower", "name": "Iris Flower Dataset", "citation": {"doi": "10.1234/iris"}},
        {"id": "iris-variant", "name": "Botanical Iris Dataset", "citation": {"doi": "10.1234/iris"}},
        {"id": "isolated-ds", "name": "Completely Unrelated Benchmark", "slug": "isolated-ds"},
    ]

    pairs = generate_candidate_pairs(ds_list)
    # cifar-10 and cifar-100 share "benchmark" and prefix "cifa"
    assert (0, 1) in pairs
    # iris-flower and iris-variant share DOI "10.1234/iris"
    assert (2, 3) in pairs
    # isolated-ds shares nothing with iris
    assert (2, 4) not in pairs


def test_candidate_blocking_equivalence_fixture() -> None:
    """Verify that candidate blocking produces 100% identical findings to brute-force reference mode on fixture."""
    fixture_datasets = [
        {
            "id": "bench-a",
            "name": "Global Climatology Weather Station Data",
            "homepage_url": "https://weather.example.org/climate",
            "publisher": {"name": "Weather Org", "type": "government"},
            "modalities": ["tabular"],
            "tasks": ["regression"],
        },
        {
            "id": "bench-b",
            "name": "Global Climatology Weather Station Data (Daily)",
            "homepage_url": "https://weather.example.org/climate",
            "publisher": {"name": "Weather Org", "type": "government"},
            "modalities": ["tabular"],
            "tasks": ["regression"],
        },
        {
            "id": "vision-v1",
            "name": "Surface Defect Inspection Dataset v1",
            "source_references": [{"url": "https://github.com/lab/surface-inspect"}],
            "publisher": {"name": "Vision Lab", "type": "academic"},
            "modalities": ["vision"],
        },
        {
            "id": "vision-v2",
            "name": "Surface Defect Inspection Dataset v2",
            "source_references": [{"url": "https://github.com/lab/surface-inspect"}],
            "publisher": {"name": "Vision Lab", "type": "academic"},
            "modalities": ["vision"],
        },
        {
            "id": "independent-one",
            "name": "Audio Speech Corpora in Swahili",
            "publisher": {"name": "Language Org"},
            "modalities": ["audio"],
        },
        {
            "id": "independent-two",
            "name": "Autonomous Radar Trajectory Streams",
            "publisher": {"name": "Driving Org"},
            "modalities": ["sensor"],
        },
    ]

    res_blocked = audit_catalog_semantic_duplicates(fixture_datasets, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(fixture_datasets, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]
    assert len(res_blocked["candidate_pairs"]) > 0


def test_cli_verify_equivalence_flag(tmp_path: Path) -> None:
    """Verify CLI --verify-equivalence flag runs successfully with exit code 0."""
    ds_dir = tmp_path / "datasets"
    ds_dir.mkdir()

    fixtures = [
        {"id": "sample-a", "name": "Sample Benchmark Alpha", "modalities": ["vision"]},
        {"id": "sample-b", "name": "Sample Benchmark Beta", "modalities": ["vision"]},
        {"id": "sample-c", "name": "Unrelated Sensor Dataset", "modalities": ["sensor"]},
    ]
    for d in fixtures:
        (ds_dir / f"{d['id']}.json").write_text(json.dumps(d), encoding="utf-8")

    out_json = tmp_path / "out.json"
    out_md = tmp_path / "out.md"

    code = main([
        "--datasets-dir", str(ds_dir),
        "--output-json", str(out_json),
        "--output-md", str(out_md),
        "--verify-equivalence",
        "--quiet",
    ])
    assert code == 0
    assert out_json.exists()
    assert out_md.exists()


# ==============================================================================
# 9b. Adversarial & Correctness Regression Tests
# ==============================================================================


def test_adversarial_fuzzy_only_differing_first_characters() -> None:
    """Verify that fuzzy-only matches with different leading characters and zero token overlap are retained.

    Reviewer Counterexample:
      Record A title: 'Abcdefghij'
      Record B title: 'Xbcdefghij'
      SequenceMatcher similarity = 0.90 >= 0.80.
    """
    records = [
        {"id": "ds-alpha", "name": "Abcdefghij"},
        {"id": "ds-beta", "name": "Xbcdefghij"},
        {"id": "ds-gamma", "name": "Completely Unrelated Dataset"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]
    assert len(res_blocked["candidate_pairs"]) == 1
    assert res_blocked["candidate_pairs"][0]["pair_id"] == "ds-alpha__ds-beta"
    assert res_blocked["candidate_pairs"][0]["matching_signals"]["title_fuzzy_similarity"] == 0.90


def test_adversarial_fuzzy_only_without_shared_tokens() -> None:
    """Verify similar titles whose individual words differ by single edit distance with zero token overlap."""
    records = [
        {"id": "rec-1", "name": "CifarTen Vision Benchmark"},
        {"id": "rec-2", "name": "CifarTan Vision Benchmark"},
        {"id": "rec-3", "name": "CifarTon Vision Benchmark"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]


def test_adversarial_substitutions_insertions_deletions() -> None:
    """Verify title pairs with internal substitutions, character insertions, and deletions."""
    records = [
        {"id": "sub-1", "name": "Medical Pathology Segmentation 2026"},
        {"id": "sub-2", "name": "Medical Pathology Segmentation 2025"},
        {"id": "ins-1", "name": "Acoustic Event Detection Suite"},
        {"id": "ins-2", "name": "Acoustic Event Detection Suite Pro"},
        {"id": "del-1", "name": "Satellite Multispectral Mapping Corpus"},
        {"id": "del-2", "name": "Satellite Multispectral Mapping"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]


def test_adversarial_short_empty_missing_and_unicode_titles() -> None:
    """Verify robust handling of very short titles (1-2 chars), empty strings, and non-ASCII Unicode."""
    records = [
        {"id": "short-1", "name": "AB"},
        {"id": "short-2", "name": "AB"},
        {"id": "empty-1", "name": ""},
        {"id": "empty-2", "name": ""},
        {"id": "unicode-1", "name": "বাংলা টেক্সট ক্লাসিফিকেশন ১"},
        {"id": "unicode-2", "name": "বাংলা টেক্সট ক্লাসিফিকেশন ২"},
        {"id": "cjk-1", "name": "日本語画像認識ベンチマーク"},
        {"id": "cjk-2", "name": "日本語画像認識ベンチマークV2"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]


def test_adversarial_exact_id_slug_and_stopword_collisions() -> None:
    """Verify detection of exact ID, slug, and titles composed solely of stopwords."""
    records = [
        {"id": "COLLISION-ID", "slug": "slug-alpha", "name": "Unique Name One"},
        {"id": "collision-id", "slug": "slug-beta", "name": "Unique Name Two"},
        {"id": "slug-1", "slug": "shared-slug-value", "name": "Distinct Title A"},
        {"id": "slug-2", "slug": "shared-slug-value", "name": "Distinct Title B"},
        {"id": "stopword-1", "name": "The In On At"},
        {"id": "stopword-2", "name": "The In On At"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]


def test_adversarial_generic_vs_specific_url_handling() -> None:
    """Verify that shared generic URLs do not trigger candidates while specific URLs do."""
    records = [
        # Generic platform roots (should NOT trigger candidate match alone)
        {"id": "gen-1", "name": "Totally Disparate Vision Dataset", "homepage_url": "https://github.com"},
        {"id": "gen-2", "name": "Unrelated Natural Speech Corpus", "homepage_url": "https://github.com"},
        # Specific project URLs (SHOULD trigger candidate match)
        {"id": "spec-1", "name": "Project Omega Dataset Part 1", "homepage_url": "https://omega-project.org/data"},
        {"id": "spec-2", "name": "Project Omega Dataset Part 2", "homepage_url": "https://omega-project.org/data"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]

    pair_ids = {p["pair_id"] for p in res_blocked["candidate_pairs"]}
    assert "spec-1__spec-2" in pair_ids
    assert "gen-1__gen-2" not in pair_ids


def test_adversarial_doi_repo_archive_and_conditional_signals() -> None:
    """Verify detection via DOI, repo/archive endpoints, and publisher+modality conditional similarity."""
    records = [
        # DOI match
        {"id": "doi-1", "name": "Alpha Benchmark", "citation": {"doi": "10.1145/3219819.3219845"}},
        {"id": "doi-2", "name": "Beta Benchmark", "citation": {"doi": "https://doi.org/10.1145/3219819.3219845"}},
        # Repo match
        {"id": "repo-1", "name": "Gamma Corpus", "source_references": [{"url": "https://github.com/org/repo-target"}]},
        {"id": "repo-2", "name": "Delta Corpus", "source_references": [{"url": "https://github.com/org/repo-target.git"}]},
        # Archive match
        {"id": "arch-1", "name": "Epsilon Set", "homepage_url": "https://zenodo.org/records/1234567"},
        {"id": "arch-2", "name": "Zeta Set", "homepage_url": "https://zenodo.org/record/1234567"},
        # Publisher + Modality conditional (token_jaccard >= 0.45, same publisher, shared modality)
        {
            "id": "pub-mod-1",
            "name": "Robotics Gripper Manipulation Sensor Logs",
            "publisher": {"name": "RoboInstitute"},
            "modalities": ["sensor", "tabular"],
        },
        {
            "id": "pub-mod-2",
            "name": "Robotics Gripper Arm Sensor Logs",
            "publisher": {"name": "RoboInstitute"},
            "modalities": ["sensor"],
        },
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]


def test_adversarial_custom_and_boundary_thresholds() -> None:
    """Verify that custom fuzzy and token thresholds and boundary values produce identical results."""
    records = [
        {"id": "ds-1", "name": "Autonomous Vehicle Perception Dataset"},
        {"id": "ds-2", "name": "Autonomous Driving Perception Benchmark"},
        {"id": "ds-3", "name": "Perception Benchmark For Autonomous Driving"},
        {"id": "ds-4", "name": "Climate Global Temperature Records"},
    ]

    threshold_cases = [
        (0.50, 0.40),
        (0.70, 0.50),
        (0.85, 0.70),
        (0.95, 0.90),
        (0.00, 0.00),  # Non-positive boundary: all pairs admitted
        (1.00, 1.00),  # Strict boundary
    ]

    for f_thresh, t_thresh in threshold_cases:
        res_blocked = audit_catalog_semantic_duplicates(
            records,
            fuzzy_threshold=f_thresh,
            token_threshold=t_thresh,
            reference_mode=False,
        )
        res_ref = audit_catalog_semantic_duplicates(
            records,
            fuzzy_threshold=f_thresh,
            token_threshold=t_thresh,
            reference_mode=True,
        )
        assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"], (
            f"Candidate pair count mismatch at thresholds ({f_thresh}, {t_thresh})"
        )
        assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"], (
            f"Candidate pairs mismatch at thresholds ({f_thresh}, {t_thresh})"
        )


def test_adversarial_missing_and_empty_name_semantics() -> None:
    """Verify that records with missing, empty, or whitespace-only names preserve exact reference semantics.

    Tests:
      - Both records missing 'name' ({} vs {})
      - Missing name vs empty name ({} vs {"name": ""})
      - Empty names ({"name": ""} vs {"name": ""})
      - Whitespace-only names ({"name": "   "} vs {"name": "\t\n"})
      - Coexistence with standard named records
    """
    records = [
        {"id": "missing-1"},
        {"id": "missing-2"},
        {"id": "empty-1", "name": ""},
        {"id": "empty-2", "name": ""},
        {"id": "whitespace-1", "name": "   "},
        {"id": "whitespace-2", "name": "\t\n  \r"},
        {"id": "normal-1", "name": "Audio Event Detection Benchmark"},
        {"id": "normal-2", "name": "Audio Event Detection Suite"},
    ]

    res_blocked = audit_catalog_semantic_duplicates(records, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(records, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]

    # Verify that all missing/empty/whitespace records pair with each other via exact_name_match
    blank_ids = ["missing-1", "missing-2", "empty-1", "empty-2", "whitespace-1", "whitespace-2"]
    pair_map = {p["pair_id"]: p for p in res_blocked["candidate_pairs"]}

    for i in range(len(blank_ids)):
        for j in range(i + 1, len(blank_ids)):
            a, b = blank_ids[i], blank_ids[j]
            p_id = f"{min(a, b)}__{max(a, b)}"
            assert p_id in pair_map, f"Missing expected candidate pair for {p_id}"
            match = pair_map[p_id]
            assert match["matching_signals"]["exact_name_match"] is True


def test_adversarial_floating_point_boundary_safety() -> None:
    """Verify epsilon boundary safety and argument ordering under exact and neighboring thresholds.

    Tests:
      - Threshold boundaries: T in {0.799999999, 0.800000000, 0.800000001}
      - Length ratio bounds exactly at 0.80: La=4, Lb=6 -> 2*4/(4+6) = 0.800000000
      - Equal ID records with different titles to test argument swap parity
    """
    records = [
        {"id": "exact-ratio-a", "name": "aaaa"},
        {"id": "exact-ratio-b", "name": "aaaaaa"},
        {"id": "equal-id", "name": "Alpha Beta Gamma"},
        {"id": "equal-id", "name": "Alpha Beta Delta"},
        {"id": "unrelated", "name": "Completely Distinct Benchmark"},
    ]

    thresholds = [0.799999999, 0.800000000, 0.800000001]
    for f_thresh in thresholds:
        res_blocked = audit_catalog_semantic_duplicates(
            records,
            fuzzy_threshold=f_thresh,
            reference_mode=False,
        )
        res_ref = audit_catalog_semantic_duplicates(
            records,
            fuzzy_threshold=f_thresh,
            reference_mode=True,
        )

        assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"], (
            f"Candidate pair count mismatch at threshold {f_thresh}"
        )
        assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"], (
            f"Candidate pairs mismatch at threshold {f_thresh}"
        )

    # At exactly 0.800000000, 'aaaa' and 'aaaaaa' ratio is exactly 0.80, so it must be a candidate
    res_80 = audit_catalog_semantic_duplicates(records, fuzzy_threshold=0.80, reference_mode=False)
    pair_ids = {p["pair_id"] for p in res_80["candidate_pairs"]}
    assert "exact-ratio-a__exact-ratio-b" in pair_ids

    # At 0.800000001 (> 0.80), ratio 0.80 does not reach the threshold
    res_above = audit_catalog_semantic_duplicates(records, fuzzy_threshold=0.800000001, reference_mode=False)
    pair_ids_above = {p["pair_id"] for p in res_above["candidate_pairs"]}
    assert "exact-ratio-a__exact-ratio-b" not in pair_ids_above


def test_deterministic_randomized_catalogs_equivalence() -> None:
    """Verify exact equivalence across multiple deterministically seeded randomized catalogs with various thresholds."""
    import random
    import string

    random.seed(1337)
    vocab = [
        "multimodal", "satellite", "pathology", "sensor", "speech", "climate",
        "trajectory", "vision", "segmentation", "radiology", "captioning", "traffic",
    ]

    for seed_iter in range(5):
        catalog: list[dict[str, Any]] = []
        for i in range(25):
            word_count = random.randint(1, 4)
            chosen_words = random.choices(vocab, k=word_count)
            title = " ".join(chosen_words)
            if random.random() < 0.25:
                # Add minor mutation
                title = "".join(c if random.random() > 0.1 else random.choice(string.ascii_lowercase) for c in title)

            catalog.append({
                "id": f"dataset-{seed_iter:02d}-{i:02d}",
                "name": title,
                "homepage_url": f"https://example.org/{random.choice(vocab)}" if random.random() < 0.2 else "",
                "citation": {"doi": f"10.1234/{random.choice(vocab)}"} if random.random() < 0.15 else {},
                "publisher": {"name": f"Pub-{random.choice(vocab)}"} if random.random() < 0.2 else {},
                "modalities": [random.choice(vocab)] if random.random() < 0.3 else [],
            })

        f_thresh = random.choice([0.65, 0.75, 0.80, 0.88])
        t_thresh = random.choice([0.45, 0.60, 0.70])

        res_blocked = audit_catalog_semantic_duplicates(
            catalog,
            fuzzy_threshold=f_thresh,
            token_threshold=t_thresh,
            reference_mode=False,
        )
        res_ref = audit_catalog_semantic_duplicates(
            catalog,
            fuzzy_threshold=f_thresh,
            token_threshold=t_thresh,
            reference_mode=True,
        )

        assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"], (
            f"Failed on randomized seed {seed_iter} at ({f_thresh}, {t_thresh})"
        )
        assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"], (
            f"Failed on randomized seed {seed_iter} at ({f_thresh}, {t_thresh})"
        )


# ==============================================================================
# 10. Deterministic Catalog Audit & Report Generation Tests
# ==============================================================================


@pytest.mark.heavy
def test_audit_catalog_deterministic_output() -> None:
    """Verify that auditing the published catalog is completely deterministic across repeated executions."""
    data_dir = DEFAULT_DATASETS_DIR
    files = sorted(data_dir.glob("*.json"))
    expected_count = len(files)
    assert expected_count > 0

    datasets = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    assert len(datasets) == expected_count
    assert len(set(d["id"] for d in datasets)) == expected_count

    res_1 = audit_catalog_semantic_duplicates(datasets)
    res_2 = audit_catalog_semantic_duplicates(datasets)

    assert res_1["audit_metadata"]["total_records_scanned"] == expected_count
    assert res_1["audit_metadata"]["total_candidate_pairs"] == res_2["audit_metadata"]["total_candidate_pairs"]
    assert res_1["audit_metadata"]["confidence_distribution"] == res_2["audit_metadata"]["confidence_distribution"]

    pair_ids_1 = [p["pair_id"] for p in res_1["candidate_pairs"]]
    pair_ids_2 = [p["pair_id"] for p in res_2["candidate_pairs"]]
    assert pair_ids_1 == pair_ids_2


def test_cli_main_generates_reports(tmp_path: Path) -> None:
    """Verify that running the audit CLI creates both JSON and Markdown reports with exit code 0."""
    json_path = tmp_path / "report.json"
    md_path = tmp_path / "summary.md"

    source_files = sorted(DEFAULT_DATASETS_DIR.glob("*.json"))
    expected_total = len(source_files)
    assert expected_total > 0

    exit_code = main([
        "--datasets-dir", str(DEFAULT_DATASETS_DIR),
        "--output-json", str(json_path),
        "--output-md", str(md_path),
        "--quiet",
    ])

    assert exit_code == 0
    assert json_path.exists()
    assert md_path.exists()

    with open(json_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    assert data["audit_metadata"]["total_records_scanned"] == expected_total
    assert data["audit_metadata"]["confidence_distribution"]["high"] == 0


@pytest.mark.heavy
def test_audit_semantic_duplicates_dynamic_counts_and_provenance(tmp_path: Path) -> None:
    """Verify dynamic pair counts, custom task/date provenance, and updated text claims."""
    from scripts.audit_semantic_duplicates import generate_markdown_summary

    files = sorted(DEFAULT_DATASETS_DIR.glob("*.json"))
    expected_total = len(files)
    assert expected_total > 0
    datasets = [json.loads(f.read_text(encoding="utf-8")) for f in files]
    assert len(datasets) == expected_total
    assert len(set(d["id"] for d in datasets)) == expected_total

    audit_task = "Task 49 — Cross-Dataset Semantic Duplicate Detection"
    audit_date = "2026-11-20"
    results = audit_catalog_semantic_duplicates(
        datasets,
        audit_task=audit_task,
        audit_date=audit_date,
    )

    meta = results["audit_metadata"]
    assert meta["audit_task"] == audit_task
    assert meta["audit_date"] == audit_date
    assert meta["total_records_scanned"] == expected_total
    expected_pairs = expected_total * (expected_total - 1) // 2
    assert meta["total_possible_pairs"] == expected_pairs

    md = generate_markdown_summary(results)
    assert f"> **Audit Task:** {audit_task}" in md
    assert f"> **Audit Date:** {audit_date}" in md
    assert f"{expected_pairs:,}" in md
    assert "360,825" not in md
    assert "625 dataset records" not in md
    assert "All 625 dataset records" not in md
    assert "Medium-confidence candidate pairs require manual review to establish scientific distinctness." in md
    assert "All medium-confidence candidate pairs have been reviewed and verified" not in md


@pytest.mark.heavy
def test_audit_catalog_candidate_blocking_equivalence() -> None:
    """Verify that candidate blocking produces 100% identical results to exhaustive brute force on full catalog."""
    files = sorted(DEFAULT_DATASETS_DIR.glob("*.json"))
    datasets = [json.loads(f.read_text(encoding="utf-8")) for f in files]

    res_blocked = audit_catalog_semantic_duplicates(datasets, reference_mode=False)
    res_ref = audit_catalog_semantic_duplicates(datasets, reference_mode=True)

    assert res_blocked["audit_metadata"]["total_candidate_pairs"] == res_ref["audit_metadata"]["total_candidate_pairs"]
    assert res_blocked["candidate_pairs"] == res_ref["candidate_pairs"]
