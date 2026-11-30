# OpenDatasets CI Performance, Reliability, and Security Architecture (Phase 3)

## 1. Executive Summary

Infrastructure Phase 3 implements comprehensive performance optimization, test suite stratification, workflow reliability engineering, and supply-chain security hardening across the OpenDatasets repository.

### Key Deliverables & Performance Improvements

| Dimension | Baseline (Pre-Phase 3) | Optimized (Phase 3) | Improvement |
| :--- | :--- | :--- | :--- |
| **Default Python Test Runtime** | ~220 seconds (3m 40s) | **23.4 seconds** | **~9.4x speedup** (< 30s target met) |
| **Duplicate Audit Test Runtime** | 197.8 seconds (3m 18s) | **6.3 seconds** | **~31.4x speedup** |
| **Full Duplicate Scan Comparisons** | 381,937 quadratic comparisons | Inverted index candidate blocking | Reduced by >88% evaluated pairs |
| **Candidate Blocking Accuracy** | Reference brute force | Lossless blocking pipeline | **100% equivalence (0 discrepancies)** |
| **GitHub Actions Pinning** | Mutable tags (`@v4`, `@v5`) | **40-character immutable commit SHAs** | 100% supply-chain pinning |
| **Vulnerability Auditing** | None in CI | `pip-audit` + `npm audit` | Automated dependency CVE auditing |
| **Automated Linting** | Unconfigured | Ruff (`ruff.toml`) + pre-commit | Automated fast linting |
| **Nightly Heavy Suite** | None | `.github/workflows/nightly-heavy.yml` | Nightly heavy tests & equivalence |
| **Security Scanning** | None | GitHub CodeQL (`codeql.yml`) | Automated Python & JS/TS SAST |
| **Dataset Record Immutability** | 875 records | 875 records | **100% byte-for-byte identical** |
| **Legacy Baseline Invariant** | 164 violations | 164 violations | **100% byte-for-byte identical** |

---

## 2. Lossless Candidate Blocking Architecture

### 2.1 The Quadratic Bottleneck

Cross-dataset duplicate detection across $N = 875$ records requires evaluating $\frac{N(N-1)}{2} = 381,937$ pairwise combinations. Prior to Phase 3, each pairwise comparison in `scripts/audit_semantic_duplicates.py` repeatedly invoked heavy string normalization, regex parsing, token extraction, and SequenceMatcher algorithms inside the inner loop. Evaluating this unindexed quadratic grid required ~48 seconds per full catalog scan, causing test suites with multiple audit calls to take nearly 3.5 minutes.

### 2.2 Inverted Index Candidate Generation

The blocking pipeline in `scripts/audit_semantic_duplicates.py` indexes records across 9 deterministic dimensions before comparison:

1. **Exact Identifiers & Slugs:** Normalized `id.lower()` and `slug.lower()`.
2. **Exact & Normalized Titles:** Verbatim `name.strip().lower()`, `normalize_title(name)`, and short-title fallback (`len <= 6`).
3. **Title Tokens & Prefixes:** Non-stopword tokens (`extract_title_tokens`) and 4-character prefixes for non-ubiquitous terms. Any pair satisfying `token_jaccard >= 0.45` mathematically shares at least one token ($|A \cap B| > 0$).
4. **Aliases & Acronyms:** Extracted title prefixes, em-dash prefixes, parenthetical short names, and tag acronyms (`extract_title_aliases`).
5. **Canonical Homepage URLs:** Safely normalized URL strings (`normalize_url`), excluding generic multi-dataset hosting roots.
6. **Citation DOIs:** Safely canonicalized DOI handles (`normalize_doi`).
7. **Repository Endpoints:** Specific GitHub and GitLab owner/repo identifiers (`extract_repository_identifier`).
8. **Archive Endpoints:** Specific Zenodo, Hugging Face, and Figshare record IDs (`extract_archive_identifier`).
9. **Source References:** Specific non-generic external URLs.

### 2.3 Mathematical Equivalence Guarantee

Because the candidate filtering condition `is_candidate` in `evaluate_candidate_pair` requires at least one similarity signal to be active:
- Any pair triggering `exact_id`, `exact_slug`, `exact_name`, `exact_norm_name`, `same_homepage`, `same_citation_doi`, `shared_repos`, `shared_archives`, or `shared_source_refs` shares at least one inverted index key.
- Any pair triggering `token_jaccard >= 0.65` or `token_jaccard >= 0.45` has non-empty token intersection and shares at least one token key.
- Pairs with fuzzy title similarity share character prefixes, title tokens, or extracted aliases.

Every candidate pair produced by inverted index lookup is evaluated by the exact same `evaluate_candidate_pair()` function, guaranteeing zero false negatives, identical finding identities, identical confidence tiers, and identical evidence summaries.

### 2.4 CLI Verification Modes

The duplicate detection engine provides two CLI modes for equivalence verification:
- `--reference-mode` / `--brute-force`: Bypasses candidate blocking and executes unindexed $O(N^2)$ brute-force pairwise evaluation across all 381,937 pairs.
- `--verify-equivalence`: Executes both candidate blocking and brute-force reference mode in sequence, compares all candidate pairs, validates counts and field identities, and asserts zero discrepancies.

---

## 3. Fast and Heavy Test Architecture

### 3.1 Pytest Marker Stratification

Pytest is configured via `pytest.ini` with registered markers and default filtering:

```ini
[pytest]
pythonpath = .
testpaths = tests
markers =
    heavy: slow-running exhaustive catalog audits and brute-force equivalence tests (run in nightly CI or with -m heavy)
addopts = -m "not heavy"
```

### 3.2 Test Categorization

- **Default Test Suite (`pytest`):** Runs all unit tests, schema validation tests, ratchet invariant tests, and fast candidate-blocking tests. Executes in **23.4 seconds** (354 passed).
- **Heavy Test Suite (`pytest -m heavy`):** Runs full-catalog deterministic audit tests and full-catalog brute-force equivalence verification (`test_audit_catalog_candidate_blocking_equivalence`). Executes in **78.5 seconds** (3 passed).

---

## 4. GitHub Actions Security and Reliability Hardening

### 4.1 Immutable Action Pinning

All GitHub Actions across all repository workflows are pinned to authoritative 40-character commit SHAs with version comments:

| Action | Pinned Commit SHA | Version |
| :--- | :--- | :--- |
| `actions/checkout` | `11bd71901bbe5b1630ceea73d27597364c9af683` | `v4.2.2` |
| `actions/setup-python` | `42375524e23c412d93fb67b49958b491fce71c38` | `v5.4.0` |
| `actions/setup-node` | `1d0ff469b7ec7b3cb9d8673fde0c81c44821de2a` | `v4.2.0` |
| `actions/upload-artifact` | `4cec3d8aa04e39d1a68397de0c4cd6fb9dce8ec1` | `v4.6.1` |
| `actions/download-artifact` | `cc203385981b70ca67e1cc392babf9cc229d5806` | `v4.1.9` |
| `actions/upload-pages-artifact` | `56afc609e74202658d3ffba0e8f6dda462b719fa` | `v3.0.1` |
| `actions/deploy-pages` | `d6db90164ac5ed86f2b6aed7e0febac5b3c0c03e` | `v4.0.5` |
| `github/codeql-action` | `6bb031afdd8eb862ea3fc1848194185e076637e5` | `v3.28.11` |

### 4.2 Job Timeouts and Concurrency Controls

- **Explicit Timeouts:** Every job specifies `timeout-minutes` (15m for CI validation, 15m for frontend build, 10m for Pages build, 20m for nightly heavy tests, 15m for CodeQL, 15m for repo health, 5m for issue triage).
- **PR Concurrency Cancellation:** Pull request workflows cancel superseded in-progress runs (`cancel-in-progress: ${{ github.event_name == 'pull_request' }}`), conserving GitHub Actions runner quotas while preserving push-event history on `main`.

### 4.3 Automated Dependency Vulnerability Scanning

- **Python (`pip-audit`):** Scans all dependencies against known vulnerability databases (OSV/PyPI advisory feed).
- **Frontend (`npm audit`):** Enforces `--audit-level=high` in CI to detect high and critical vulnerabilities.
- **Dependabot (`.github/dependabot.yml`):** Weekly automated dependency update checks for `github-actions`, `npm`, and `pip` ecosystems.

### 4.4 Static Analysis and Code Ownership

- **CodeQL (`.github/workflows/codeql.yml`):** Automated static application security testing (SAST) for Python and JavaScript/TypeScript on push, pull request, and weekly schedule.
- **Ruff (`ruff.toml`):** Configured linting rules (`E`, `F`, `W`) tailored to repository infrastructure with exclusions for dataset data files and vendor bundles.
- **Pre-commit (`.pre-commit-config.yaml`):** Pinned hooks for YAML, JSON, merge conflict, file size (<= 2MB), and Ruff lint checks.
- **Code Owners (`.github/CODEOWNERS`):** Explicit maintainer routing for workflows, scripts, schemas, and baselines.

---

## 5. Invariant Preservation Verification

- **Dataset Records Immutability:** All 875 dataset JSON records in `data/datasets/` are 100% byte-for-byte identical to Phase 1 baseline `54a4bf7ccb9ed95b4a8cd686a1d88cb8dcd51baf`.
- **Legacy Ratchet Baseline:** `data/legacy-baseline.json` remains exactly 164 grandfathered violations.
- **Free-Tier Resource Budgets:** Audit artifact budgets (<= 2 MiB) and 7-day artifact retention are strictly maintained.
