"""Unit test suite for OpenDatasets Canonical Task and Tag Taxonomy Registry."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.taxonomy_registry import (
    FAMILY_TO_TASKS,
    TAG_SYNONYMS,
    TASK_TO_FAMILY,
    audit_catalog_taxonomy,
    get_canonical_task_family,
    get_dataset_canonical_tasks,
    main,
    normalize_dataset_tags,
    normalize_tag,
)


def test_taxonomy_coverage_and_invariants() -> None:
    """Verify that all tasks in the taxonomy map to valid canonical families."""
    assert len(TASK_TO_FAMILY) == 704
    assert len(FAMILY_TO_TASKS) >= 65 and len(FAMILY_TO_TASKS) <= 80

    for task, family in TASK_TO_FAMILY.items():
        assert isinstance(task, str)
        assert isinstance(family, str)
        assert family in FAMILY_TO_TASKS
        assert task in FAMILY_TO_TASKS[family]


def test_get_canonical_task_family() -> None:
    """Verify single task resolution with exact match, normalization, and fallback."""
    # Exact known tasks
    assert get_canonical_task_family("image-classification") == "image-classification"
    assert get_canonical_task_family("question-answering") == "question-answering"
    assert get_canonical_task_family("sentiment-analysis") == "text-classification"
    assert get_canonical_task_family("object-detection") == "object-detection"

    # Case insensitivity & whitespace trimming
    assert get_canonical_task_family("  IMAGE-CLASSIFICATION  ") == "image-classification"
    assert get_canonical_task_family("Question-Answering") == "question-answering"

    # Unknown fallback
    assert get_canonical_task_family("completely-unknown-fantasy-task-12345") == "other"
    assert get_canonical_task_family("") == "other"
    assert get_canonical_task_family(None) == "other"  # type: ignore[arg-type]


def test_get_dataset_canonical_tasks() -> None:
    """Verify dataset task extraction with deduplication, order preservation, and dictionary handling."""
    sample_dataset = {
        "tasks": [
            "image-classification",
            "fine-grained-image-classification",  # Both map to image-classification
            "object-detection",
        ]
    }
    families = get_dataset_canonical_tasks(sample_dataset)
    assert families == ["image-classification", "object-detection"]

    # List input
    task_list = ["speech-recognition", "automatic-speech-recognition", "text-classification"]
    families_list = get_dataset_canonical_tasks(task_list)
    assert families_list == ["speech-recognition", "text-classification"]

    # Edge cases
    assert get_dataset_canonical_tasks({}) == []
    assert get_dataset_canonical_tasks([]) == []
    assert get_dataset_canonical_tasks(None) == []  # type: ignore[arg-type]


def test_tag_normalization() -> None:
    """Verify conservative tag synonym mapping and normalization idempotency."""
    assert normalize_tag("bengali") == "bangla"
    assert normalize_tag("benchmarks") == "benchmark"
    assert normalize_tag("evaluation-benchmark") == "benchmark"
    assert normalize_tag("cv") == "computer-vision"
    assert normalize_tag("image-dataset") == "vision"

    # Already canonical tags unchanged
    assert normalize_tag("bangla") == "bangla"
    assert normalize_tag("computer-vision") == "computer-vision"
    assert normalize_tag("nlp") == "nlp"

    # Edge cases
    assert normalize_tag("") == ""
    assert normalize_tag(None) == ""  # type: ignore[arg-type]


def test_normalize_dataset_tags() -> None:
    """Verify deduplication and normalization of tag lists."""
    raw_tags = ["bengali", "bangla", "nlp", "benchmarks", "benchmark"]
    normalized = normalize_dataset_tags(raw_tags)
    assert normalized == ["bangla", "nlp", "benchmark"]


def test_audit_catalog_taxonomy() -> None:
    """Verify full audit over the authoritative catalog files."""
    report = audit_catalog_taxonomy()
    assert report["total_datasets"] == 875
    assert report["unique_raw_tasks"] == 704
    assert report["covered_raw_tasks"] == 704
    assert report["task_coverage_ratio"] == 1.0
    assert report["canonical_families_count"] == len(FAMILY_TO_TASKS)
    assert report["active_canonical_families"] == len(FAMILY_TO_TASKS)
    assert report["unique_raw_tags"] == 1981
    assert report["normalized_synonyms_count"] == len(TAG_SYNONYMS)


def test_cli_main(capsys: pytest.CaptureFixture[str]) -> None:
    """Verify CLI interface runs cleanly with standard and JSON formatting."""
    code = main(["--audit"])
    assert code == 0
    captured = capsys.readouterr()
    assert "OpenDatasets Taxonomy Registry Audit" in captured.out
    assert "Datasets Audited:            875" in captured.out

    code_json = main(["--json"])
    assert code_json == 0
    captured_json = capsys.readouterr()
    data = json.loads(captured_json.out)
    assert data["total_datasets"] == 875
    assert data["task_coverage_ratio"] == 1.0


def test_semantic_domain_correctness() -> None:
    """Verify that task mappings preserve scientific domain, modality, and task type.

    Explicitly tests against historic flawed regex substring collisions:
    - Unanchored 'ner' collisions in generation
    - Unanchored 'detection' collisions in signals/climate/moderation
    - Unanchored 'tracking' collisions in dialogue/emotion
    - Unanchored 'alignment' collisions in geometry vs safety
    - Unanchored 'graph' collisions in polysomnography/seismocardiography
    """
    # 1. Prompt counterexamples
    assert get_canonical_task_family("agricultural-robotics") == "embodied-ai"
    assert get_canonical_task_family("audio-generation") == "audio-synthesis"
    assert get_canonical_task_family("acoustic-scene-classification") == "audio-classification"
    assert get_canonical_task_family("ai-generated-text-detection") == "text-classification"
    assert get_canonical_task_family("arrhythmia-detection") == "biomedical-signal-analysis"
    assert get_canonical_task_family("aquatic-ecosystem-health-monitoring") == "environmental-monitoring"

    # 2. Audio & Acoustic purity (no mapping to vision object-detection or text NER)
    assert get_canonical_task_family("acoustic-event-detection") == "audio-classification"
    assert get_canonical_task_family("sound-event-detection") == "audio-classification"
    assert get_canonical_task_family("pathological-voice-detection") == "acoustic-analysis"
    assert get_canonical_task_family("pitch-detection") == "music-information-retrieval"
    assert get_canonical_task_family("speech-emotion-recognition") == "audio-classification"

    # 3. OCR / Scene Text (never general object-detection)
    assert get_canonical_task_family("curved-text-detection") == "optical-character-recognition"
    assert get_canonical_task_family("scene-text-detection") == "optical-character-recognition"
    assert get_canonical_task_family("scene-text-localization") == "optical-character-recognition"
    assert get_canonical_task_family("text-detection") == "optical-character-recognition"
    assert get_canonical_task_family("table-detection") == "document-understanding"

    # 4. Biomedical Signals (never object-detection or graph-learning)
    assert get_canonical_task_family("atrial-fibrillation-detection") == "biomedical-signal-analysis"
    assert get_canonical_task_family("heartbeat-detection") == "biomedical-signal-analysis"
    assert get_canonical_task_family("fetal-hypoxia-detection") == "biomedical-signal-analysis"
    assert get_canonical_task_family("sleep-apnea-detection") == "biomedical-signal-analysis"
    assert get_canonical_task_family("polysomnography-analysis") == "biomedical-signal-analysis"
    assert get_canonical_task_family("seismocardiography") == "biomedical-signal-analysis"
    assert get_canonical_task_family("waveform-segmentation") == "biomedical-signal-analysis"

    # 5. Environmental & Climate (never object-detection or clinical)
    assert get_canonical_task_family("active-fire-detection") == "environmental-monitoring"
    assert get_canonical_task_family("biomass-burning-accounting") == "environmental-monitoring"
    assert get_canonical_task_family("climate-anomaly-detection") == "earth-climate-modeling"
    assert get_canonical_task_family("crop-phenology-tracking") == "agricultural-monitoring"
    assert get_canonical_task_family("thermal-anomaly-tracking") == "environmental-monitoring"
    assert get_canonical_task_family("vegetation-health-monitoring") == "agricultural-monitoring"

    # 6. Graph Learning (never tabular-classification or tabular-regression)
    assert get_canonical_task_family("graph-classification") == "graph-learning"
    assert get_canonical_task_family("node-classification") == "graph-learning"
    assert get_canonical_task_family("graph-regression") == "graph-learning"
    assert get_canonical_task_family("link-prediction") == "graph-learning"

    # 7. Alignment / Geometry (never safety-alignment)
    assert get_canonical_task_family("face-alignment") == "pose-estimation"
    assert get_canonical_task_family("image-alignment") == "image-classification"

    # 8. Tracking & SLAM (no dialogue or emotion in visual-tracking)
    assert get_canonical_task_family("dialogue-state-tracking") == "dialogue-systems"
    assert get_canonical_task_family("visual-slam") == "slam-and-odometry"
    assert get_canonical_task_family("lidar-odometry") == "slam-and-odometry"
    assert get_canonical_task_family("robot-localization") == "slam-and-odometry"

    # 9. NLP & Content Moderation (never object-detection)
    assert get_canonical_task_family("hate-speech-detection") == "text-classification"
    assert get_canonical_task_family("spam-detection") == "text-classification"
    assert get_canonical_task_family("customer-segmentation") == "tabular-classification"

