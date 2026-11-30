# OpenDatasets — Infrastructure Phase 4: Deferred Metadata Scope & Technical Strategy

- **Document Version:** 1.0.0
- **Tracking Issue:** Related to #87
- **Parent Roadmap:** Related to #65
- **Pull Request:** #88 (`feat/issue-65-phase-4-legacy-metadata`)
- **Authoritative Base Commit:** `95b963dcaeb86cc1269730ba1c5ef224f098fe27`
- **Reviewed Head Commit:** `9fc841fddf4154d45e92df54c6b052fec0adfcb9`
- **Status:** Ratified Reference Specification

---

## 1. Executive Summary & Guiding Principles

Infrastructure Phase 4 established the evidence-gated remediation of legacy dataset metadata within the OpenDatasets catalog (875 dataset records). A fundamental design requirement governed this phase:

> **Core Invariant: Scientific correctness takes absolute priority over numerical violation reduction.**
> Metadata must never be fabricated, guessed, or approximated to satisfy automated linter rules or artificially lower baseline exception counts.

Under Phase 4B, exactly **51 legacy exceptions** were resolved through strict, primary-source verification with non-templated provenance:
- **21 standalone formatting anomalies** (`FMT-001`: trailing newline normalizations)
- **2 verified non-commercial license statuses** (`LIC-002`: `anli` under CC-BY-NC-4.0, `sciq` under CC-BY-NC-3.0)
- **1 language tag canonicalization** (`LANG-001`: `common-voice` normalization from descriptive string `"multilingual"` to canonical BCP 47 `"mul"`)
- **27 premier multilingual/monolingual benchmarks** (`LANG-002`: verified from peer-reviewed papers, official releases, and documented corpus sections)

The remaining **113 historical exceptions** are explicitly retained in `data/legacy-baseline.json` as grandfathered technical debt. This document establishes the exact scope, technical rationale, and target roadmap phases for resolving all deferred metadata tasks.

---

## 2. Inventory of Unresolved Technical Debt

| Category | Description | Count | Current Status | Target Phase |
| :--- | :--- | :---: | :--- | :--- |
| **Language Metadata (Ambiguous / Biological)** | Non-linguistic or multi-modal datasets where language assignment is ambiguous | 5 | Retained in `legacy-baseline.json` (`LANG-002`) | Phase 5 (Schema) |
| **Language Metadata (Coupled Formatting)** | Records with both formatting and language debt; left untouched to preserve baseline | 18 | Retained in `legacy-baseline.json` (`LANG-002`, `FMT-001`) | Phase 5 / 6 |
| **Language Metadata (Unverified Benchmarks)** | Datasets requiring primary literature retrieval and author confirmation | 47 | Retained in `legacy-baseline.json` (`LANG-002`) | Phase 6 (Curation) |
| **Sample-Count Units** | Continuous physical, earth, and environmental datasets lacking discrete sample units | 25 | Retained in `legacy-baseline.json` (`SMP-001`) | Phase 5 (Schema) |
| **Split-Count Arithmetic Discrepancies** | Datasets where `total != sum(splits)` due to partial benchmarking or held-out tests | 29 | Audited in evidence manifest; schema neutral | Phase 5 (Schema) |
| **Ambiguous Task Mappings** | Application domains and high-level contexts mapped to explicit `unresolved` state | 12 | Isolated in `scripts/taxonomy_registry.py` | Phase 5 (Taxonomy) |
| **Mid-Word Truncated Slugs** | 45-character truncated identifiers requiring URL redirection infrastructure | 20 | Cataloged in `TRUNCATED_SLUGS_PROPOSAL` | Phase 7 (Routing) |
| **Exact 45-Char Complete Slugs** | Word-complete slugs at character boundary to preserve as immutable | 2 | Cataloged in `TRUNCATED_SLUGS_PROPOSAL` | Permanent Invariant |

---

## 3. Unresolved Language Metadata (70 Retained Exceptions)

A total of 70 `LANG-002` violations remain grandfathered in `data/legacy-baseline.json`. They are categorized into three distinct operational groups:

### 3.1 Ambiguous, Biological, or Non-Linguistic Datasets (5 Records)
These datasets represent modalities where assigning standard human language tags (`en`, `mul`, etc.) or the generic undetermined code `und` misrepresents the scientific nature of the asset:
1. `proteinnet`: Standardized benchmark of protein sequences and 3D atomic coordinates. While amino acid sequences have alphabet representation, treating biological macromolecules as natural language is domain-inappropriate.
2. `geobench`: Multispectral Earth observation satellite imagery benchmark. Contains zero textual annotations; labeling as natural language is invalid.
3. `physionet-challenge-2021`: 12-lead diagnostic electrocardiogram (ECG) time series. Annotations consist of clinical diagnostic codes and physiological signals.
4. `chime-multichannel-speech-enhancement`: Multichannel acoustic audio recordings for noise reduction. While speech is recorded, the evaluation focuses on acoustic signal enhancement rather than linguistic transcription.
5. `multimodal-physiological-sensor-sleep-apnea-e`: Polysomnography and physiological sensor recordings. Contains sensor channels (EEG, ECG, SpO2) without textual content.

**Resolution Strategy (Phase 5):** Enhance the dataset schema to explicitly model modality-specific language applicability (e.g., `language_applicable: false` or modality requirements), allowing non-linguistic datasets to pass validation without arbitrary language tag assignment.

### 3.2 Coupled Formatting and Language Debt (18 Records)
Under the OpenDatasets ratchet invariant, modifying any dataset file relative to the base commit activates strict validation for all rules on that file. Consequently, 18 records exhibiting both `FMT-001` (missing trailing newline) and unverified `LANG-002` violations were restored byte-for-byte to base commit `95b963dcaeb86cc1269730ba1c5ef224f098fe27`:
- `a-okvqa`, `break`, `commonsenseqa`, `droid-robot-manipulation`, `libero`, `indicxnli`, `nusax-senti`, `plantexpertvqa`, `robocasa-365`, `robomind`, `sib-200`, `social-iqa`, `taco-play`, `viquae`, `visual-spatial-reasoning`, `visualcomet`, `vizwiz-vqa`, `vqa-rad`.

**Resolution Strategy (Phase 5/6):** These records will be remediated in a coordinated batch once primary source literature and author verifications are completed for their language distributions.

### 3.3 Unverified Single-Violation Benchmarks (47 Records)
The remaining 47 records are language datasets that were historically migrated without primary citation references. Rather than applying templated descriptions or generic assumptions:
- Each record remains in `data/legacy-baseline.json`.
- A verified accession process requiring paper section references, published release tags, and author documentation will be executed in Phase 6.

---

## 4. Missing Sample-Count Units (25 Retained Exceptions)

The current schema requires `sample_count.unit` when `sample_count.total` is defined (`SMP-001`). For 25 scientific datasets representing continuous earth systems, satellite observations, and environmental telemetry, simple discrete units (such as "samples" or "images") are scientifically misleading:
- **Atmospheric & Climate Reanalysis:** `era5-atmospheric-reanalysis`, `era5-land-reanalysis`, `cams-atmospheric-composition`, `berkeley-earth-temperature`, `worldclim-2`.
- **Hydrological & Oceanographic Telemetry:** `argo-ocean-profiling-floats`, `grdc-river-discharge`, `chirps-precipitation`, `gfed-fire-emissions`.
- **Ecological & Biodiversity Registries:** `gbif-occurrence-data`, `ebird-basic-dataset`.
- **Continuous Sensor & Waveform Streams:** `mit-bih-arrhythmia`, `ptb-diagnostic-ecg`, `wesad-wearable-stress`, `sleep-edfx`.

**Scientific Rationale:** Slicing continuous 4D spatio-temporal tensor fields (e.g. ERA5 hourly global atmospheric levels on latitude/longitude grids) into integer "samples" creates false precision. 

**Resolution Strategy (Phase 5):** Schema extension introducing structured scientific unit ontologies:
```json
"sample_count": {
  "total": 1250000,
  "unit_ontology": {
    "type": "spatiotemporal_grid",
    "resolution": "0.25_degree_hourly",
    "canonical_quantity": "reanalysis_field_slices"
  }
}
```

---

## 5. Split-Count Semantics & Partition Completeness (29 Audited Records)

An exhaustive audit of the 875 dataset records identified 29 datasets where `sample_count.total != sum(sample_count.splits)`:
- Examples: `ava-action` (Total: 1,620,000 action intervals vs. 430 video segments), `cityscapes` (Total: 25,000 annotated images vs. 5,000 fine-annotated benchmark splits), `imagenet-1k` (Total: 1,419,712 images vs. 1,331,167 train/val/test splits).

**Root Cause:** The discrepancy arises from valid scientific practices:
1. **Multi-Granular Units:** Total counts represent fine-grained annotations (e.g., bounding boxes, dialogue turns, audio frames), while split counts represent container units (e.g., images, sessions, video clips).
2. **Partial Benchmark Releases:** Certain evaluation sets are unreleased or withheld for blind competition evaluation (e.g., test split annotations held privately on evaluation servers).
3. **Subsampled Benchmarks:** Canonical benchmark splits represent curated subsets of a much larger raw dataset archive.

**Resolution Strategy (Phase 5):** Rather than forcing artificial arithmetic equality, Phase 5 will introduce a formal `partition_completeness` attribute to the schema:
- `exhaustive`: Split sums exactly match the cataloged total samples.
- `partial`: Splits represent a verified, released, or evaluated subset of the broader archive.
- `unreleased_evaluation`: Evaluation splits are withheld on external benchmark leaderboards.
- `hierarchical_container`: Splits count container objects while total counts constituent annotations.

All 29 audited records are cataloged with source URLs and rationale in `docs/metadata/phase4-evidence-manifest.json`.

---

## 6. Mixed Dataset Licensing & Ambiguous Rights

Automated checkers flag non-standard license strings (`LIC-002`). Phase 4 strictly resolved datasets where unambiguous legal notices exist:
- `anli`: Identified as `verified_non_commercial` under CC-BY-NC-4.0 in official Meta AI repository.
- `sciq`: Identified as `verified_non_commercial` under CC-BY-NC-3.0 in official AllenAI distribution terms.

**Deferred Scope:**
- Datasets distributed under composite terms (e.g., permissive software license for loader code alongside restricted non-commercial terms for underlying raw audio/video).
- Dual-licensed academic assets requiring institution-specific access agreements (e.g. MIMIC, PhysioNet credentials).
- These datasets remain in the baseline until Phase 6 legal curation establishes composite license schemas.

---

## 7. Preparatory Task Taxonomy & Registry Architecture

In `scripts/taxonomy_registry.py`, a rigorous 69-family canonical taxonomy registry was formalized. Rather than forcing domain tags into inaccurate ML tasks, **12 ambiguous application and context tags** were isolated into an explicit `unresolved` state:
- `accessibility`, `association-rule-mining`, `biomedical-nlp`, `civil-engineering`, `clinical-nlp`, `decision-support`, `economic-analysis`, `educational-nlp`, `financial-nlp`, `legal-nlp`, `pattern-analysis`, `radar-signal-processing`.

### 7.1 Separation of Domain vs. Functional Task
An engineering benchmark should not map `civil-engineering` to `image-classification`, nor should `biomedical-nlp` be forcibly mapped to `named-entity-recognition`.
- **Functional Task:** The core mathematical or algorithmic operation (e.g., classification, segmentation, translation, object detection).
- **Application Domain:** The operational field of application (e.g., clinical healthcare, civil infrastructure, agriculture, legal jurisprudence).

**Phase 5 Taxonomy Plan:** The taxonomy schema will decouple `tasks` (algorithmic capability) from `domains` (industry/scientific context), allowing datasets to specify both dimensions cleanly without semantic corruption.

---

## 8. URL Key Immutability & Truncated Slug Migration

The catalog contains 22 dataset identifiers that hit the legacy 45-character slug limitation during initial import:
- **20 mid-word truncations:** e.g., `airc-labwsn-synchronized-multimodal-node-leve`, `banglacineaspect-aspect-based-sentiment-analy`, `banglahatelens-3d-three-dimensional-bengali-h`.
- **2 word-complete 45-character identifiers:** `banglaauth-12-bangla-literary-text-authorship`, `guava-leaf-disease-pest-damage-classification`.

### 8.1 URL Stability Invariant
In production, dataset slugs serve as primary keys in URLs (`/datasets/{slug}`). Modifying slugs in Phase 4 would break existing public bookmarks, academic citations, and external API integrations.

### 8.2 Migration Architecture (Phase 7)
In Phase 7, slug migration will be implemented with complete backwards compatibility:
1. Introduction of `slug_aliases: list[str]` in `dataset.v1.schema.json`.
2. Static redirect generator emitting HTTP 301 / client-side redirects from legacy truncated slugs to canonical slugs.
3. Automated database and routing migration without breaking existing external references.

---

## 9. Verification Evidence Schema Specification

All metadata remediations executed in Phase 4 and all future phases must conform to the machine-readable evidence schema implemented in `docs/metadata/phase4-evidence-manifest.json`:

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "dataset_id": "string",
  "rule_id": "string",
  "field_path": "string",
  "previous_value": "any",
  "proposed_value": "any",
  "evidence": {
    "source_url": "string (valid HTTPS URL)",
    "excerpt_or_section": "string (specific section, table, or README line)",
    "dataset_version": "string (commit SHA, release tag, or publication version)",
    "access_result": "string (independent access and verification confirmation)",
    "rationale": "string (scientific justification linking source to proposed value)"
  }
}
```

This ensures full auditability and reproducible scientific provenance across all future catalog curation cycles.

---

## 10. Verification and Ratchet Compliance Summary

- **Total Catalog Size:** 875 dataset records (unchanged, zero additions/deletions).
- **Modified Records (Phase 4B):** Exactly 51 dataset records.
- **Untouched Records:** Exactly 824 dataset records (byte-for-byte identical to base commit `95b963dcaeb86cc1269730ba1c5ef224f098fe27`).
- **Grandfathered Baseline Exceptions:** Reduced monotonically from **164** to **113** exceptions.
- **Ratchet Invariant:** Fully satisfied ($113 \subset 164$, zero newly introduced violations, zero fatal schema errors).
