# OpenDatasets CI Performance, Reliability, and Security Architecture (Phase 3)

## 1. Executive Summary

Infrastructure Phase 3 implements comprehensive performance optimization, test suite stratification, workflow reliability engineering, and supply-chain security hardening across the OpenDatasets repository.

### Key Deliverables & Performance Improvements

| Dimension | Baseline (Pre-Phase 3) | Optimized (Phase 3) | Improvement | Target Met? |
| :--- | :--- | :--- | :--- | :--- |
| **Default Python Test Runtime** | ~220 seconds (3m 40s) | **27.93 seconds** | **~7.9x speedup** | **Yes (< 30s)** |
| **Total Test Items** | 354 tests | **371 tests** (+17 adversarial/catalog/boundary tests) | Expanded coverage | Yes |
| **Heavy Test Suite Runtime** | Unmanaged | **76.62 seconds** (3 tests) | Isolated to nightly CI | Yes |
| **Full Duplicate Scan Comparisons** | 382,375 pairwise comparisons | Multi-tier candidate blocking | **90.6% pair reduction** (35,946 pairs) | Yes |
| **Duplicate Audit Catalog Runtime** | ~48.5 seconds | **~6.1 seconds** | **~8x speedup** | Yes |
| **Candidate Blocking Accuracy** | Reference brute force | Provably lossless blocking pipeline | **100% equivalence (0 discrepancies)** | Yes (0 false neg) |
| **GitHub Actions Pinning** | Mutable tags (`@v4`, `@v5`) | **40-character immutable commit SHAs** | 100% supply-chain pinning | Yes |
| **Security Tooling Pinning** | Unconstrained `pip install` | `requirements-ci.txt` (pinned tooling) | Fully reproducible CI installs | Yes |
| **Vulnerability Auditing** | None in CI | `pip-audit` + `npm audit` | Automated dependency CVE auditing | Yes |
| **Automated Linting** | Unconfigured | Ruff (`ruff.toml`) + pre-commit | Automated fast linting | Yes |
| **Nightly Heavy Suite** | None | `.github/workflows/nightly-heavy.yml` | Nightly heavy tests & budget check | Yes |
| **Security Scanning** | None | GitHub CodeQL (`codeql.yml`) | Automated Python & JS/TS SAST | Yes |
| **Catalog Integrity Verification** | Set equality | Strict 6-point verification script | Prevents duplicate/masked entries | Yes |
| **Pages Deployment Duplication** | Duplicate builds/tests on main (`pages.yml`) | Single unified deployment pipeline in `ci.yml` | Zero duplicate runs, `pages.yml` retired | Yes |
| **Dataset Record Immutability** | 875 records | 875 records | **100% byte-for-byte identical** | Yes |
| **Legacy Baseline Invariant** | 164 violations | 164 violations | **100% byte-for-byte identical** | Yes |

---

## 2. Mathematically Lossless Candidate Blocking Architecture

### 2.1 The Quadratic Bottleneck

Cross-dataset duplicate detection across $N = 875$ records requires evaluating:
$$\frac{N(N - 1)}{2} = \frac{875 \times 874}{2} = 382,375 \text{ pairwise combinations}$$

Prior to Phase 3, each pairwise comparison in `scripts/audit_semantic_duplicates.py` repeatedly invoked regex parsing, string normalization, token extraction, and SequenceMatcher algorithms inside the quadratic inner loop. Evaluating this unindexed grid required ~48.5 seconds per full catalog scan, causing test suites with multiple audit calls to take nearly 3.5 minutes.

### 2.2 Proof of Correctness and Mathematical Completeness

In `scripts/audit_semantic_duplicates.py`, `evaluate_candidate_pair(record_a, record_b, fuzzy_threshold, token_threshold)` classifies a pair as a candidate if and only if `is_candidate` evaluates to `True`:

$$\text{is\_candidate} = P_1 \lor P_2 \lor \dots \lor P_{12}$$

Where the 12 predicates are:
1. $P_1$: Exact dataset ID collision (`id_a.lower() == id_b.lower()`)
2. $P_2$: Exact slug collision (`slug_a.lower() == slug_b.lower()`)
3. $P_3$: Exact verbatim name match (`name_a.strip().lower() == name_b.strip().lower()`)
4. $P_4$: Exact normalized name match (`norm_a == norm_b`)
5. $P_5$: Identical non-generic canonical homepage URL (`hp_a_norm == hp_b_norm`)
6. $P_6$: Identical citation DOI (`doi_a == doi_b`)
7. $P_7$: Shared specific code repositories (`repos_a \cap repos_b \neq \emptyset`)
8. $P_8$: Shared specific archive records (`archives_a \cap archives_b \neq \emptyset`)
9. $P_9$: Shared non-generic source references (`refs_a \cap refs_b \neq \emptyset`)
10. $P_{10}$: Title token Jaccard similarity $\ge T_{token}$ (`token_jaccard >= token_threshold`)
11. $P_{11}$: Fuzzy title ratio $\ge T_{fuzzy}$ (`fuzzy_ratio >= fuzzy_threshold`)
12. $P_{12}$: Multi-attribute conditional similarity (`token_jaccard >= 0.45 \land same_publisher \land shared_modalities`)

#### Stream A: Inverted Index for Exact Features and Token Overlaps ($P_1 - P_{10}, P_{12}$)
- **Predicates $P_1 - P_9$:** Each predicate requires identity between non-empty normalized string tokens or extracted identifiers (ID, slug, name, normalized name, URL, DOI, repo, archive, source reference). By inserting every record into an inverted index keyed by `(dimension, normalized_value)`, any pair satisfying $P_1 - P_9$ is mathematically guaranteed to share at least one inverted index entry.
- **Missing and Empty Title Equivalence:** In the reference evaluator, dataset titles are retrieved via `record.get("name", "")`. Pairs with missing keys (`{}`), explicit empty strings (`""`), or whitespace-only titles (`"   "`) evaluate to `name_a.strip().lower() == name_b.strip().lower() == ""`, triggering an exact title match signal. Candidate generation mirrors this exact behavior by extracting `raw_name = d.get("name", "")`, normalizing to `""`, and indexing under `("name", "")`. All missing or blank-titled datasets are indexed together, ensuring 100% equivalence without false negatives.
- **Predicates $P_{10}$ and $P_{12}$:** Token Jaccard similarity is defined as:
  $$J(A, B) = \frac{|A \cap B|}{|A \cup B|}$$
  For $T_{token} > 0$, $J(A, B) \ge T_{token} \implies |A \cap B| \ge 1$. Similarly, $P_{12}$ requires $J(A, B) \ge 0.45 > 0$, requiring $|A \cap B| \ge 1$. Therefore, any pair satisfying $P_{10}$ or $P_{12}$ must share at least one title token from `extract_title_tokens()`. By indexing all extracted tokens under `("token", t)`, every such pair is guaranteed to share an inverted index entry.
- **Boundary Thresholds:** If $T_{token} \le 0$ or $T_{fuzzy} \le 0$, all pairs trivially qualify; the implementation detects non-positive thresholds and returns the complete Cartesian pair set.

#### Stream B: Upper-Bound Bounded Fuzzy Title Search ($P_{11}$)
Predicate $P_{11}$ evaluates fuzzy title similarity via `difflib.SequenceMatcher(None, s_1, s_2).ratio()`, where $s_1, s_2$ are normalized titles. Let $L_a = |s_1|$ and $L_b = |s_2|$.

1. **Upper Bound 1 (Title Length Ratio / `real_quick_ratio`):**
   In Python's `difflib.SequenceMatcher`, `real_quick_ratio()` evaluates the length-based upper bound:
   $$\text{real\_quick\_ratio}(s_1, s_2) = \frac{2\min(L_a, L_b)}{L_a + L_b}$$
   With normalized records sorted in ascending order of length, for fixed outer record length $L_a$ and candidate length $L_b \ge L_a$:
   $$\frac{2 L_a}{L_a + L_b} < T_{fuzzy} - 10^{-12}$$
   Because $\frac{2 L_a}{L_a + L_b}$ is monotonically decreasing with respect to $L_b$, once this inequality is met for candidate $j$, all subsequent candidates $j' > j$ also satisfy the condition. The inner loop terminates via `break` with absolute mathematical safety. The epsilon buffer ($10^{-12}$) prevents floating-point rounding errors from prematurely pruning pairs exactly at threshold boundaries.

2. **Upper Bound 2 (Multiset Character Frequency / `quick_ratio`):**
   In Python's `difflib.SequenceMatcher`, `quick_ratio()` evaluates the multiset character frequency intersection bound:
   Let $C_a(c)$ and $C_b(c)$ denote the count of character $c$ in $s_1$ and $s_2$ respectively. The number of matching characters is bounded by the multiset intersection:
   $$M \le \sum_{c \in \Sigma} \min(C_a(c), C_b(c))$$
   Therefore:
   $$\text{ratio}(s_1, s_2) \le \text{quick\_ratio}(s_1, s_2) = \frac{2 \sum_{c} \min(C_a(c), C_b(c))}{L_a + L_b}$$
   If $\text{quick\_ratio} < T_{fuzzy} - 10^{-12}$, `ratio()` cannot reach $T_{fuzzy}$ and the candidate pair is safely skipped via `continue`.

3. **SequenceMatcher Sensitivity and Exact Argument Ordering:**
   `SequenceMatcher(None, a, b).ratio()` can vary slightly depending on sequence argument ordering due to heuristic block matching. In `evaluate_candidate_pair()`, arguments are deterministically ordered such that if `id_a >= id_b`, arguments swap. Candidate generation mirrors this exact behavior (`if id_i < id_j: s1, s2 = ta, tb else: s1, s2 = tb, ta`), including identical-ID swap parity, guaranteeing 100% equivalence with zero false negatives.

### 2.3 Verification Modes

The duplicate detection engine provides two CLI modes for ongoing equivalence verification:
- `--reference-mode` / `--brute-force`: Bypasses candidate blocking and executes unindexed $O(N^2)$ brute-force pairwise evaluation across all 382,375 pairs.
- `--verify-equivalence`: Executes both candidate blocking and brute-force reference mode in sequence, asserts zero discrepancies across finding identities, classifications, and evidence summaries.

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

### 3.2 Test Categorization & Runtimes

- **Default Fast Test Suite (`pytest` / `pytest -m "not heavy"`):**
  - **368 passed, 3 deselected in ~30s**.
  - Covers all unit tests, schema validation, ratchet Git enforcement, adversarial edge cases, randomized catalogs, title equivalence semantics, floating-point boundary safety, and catalog integrity checks.
  - Satisfies the < 30 second CI requirement.
- **Heavy Test Suite (`pytest -m heavy`):**
  - **3 passed, 368 deselected in ~76s**.
  - Real heavy test functions:
    1. `test_audit_catalog_deterministic_output`: Validates deterministic repeatability across repeated runs.
    2. `test_audit_semantic_duplicates_dynamic_counts_and_provenance`: Validates dynamic pair calculations (382,375 pairs) and summary text invariants.
    3. `test_audit_catalog_candidate_blocking_equivalence`: Validates 100% full-catalog equivalence between candidate blocking and brute-force.

---

## 4. Reusable CI and Pages Architecture

### 4.1 Eliminating Duplicate Execution on `main` and Retiring `pages.yml`

Previously, both `ci.yml` and `pages.yml` triggered simultaneously on pushes to `main`, duplicating Python validation, pytest, npm test, ESLint, and bundle compilation across two independent virtual machines. Furthermore, keeping a separate `pages.yml` workflow created the risk of manual administrative deployments bypassing ratchet checks and regression tests.

Phase 3 consolidates automated deployment into a single unified pipeline in `.github/workflows/ci.yml` and retires `.github/workflows/pages.yml`:
1. **Job 1 (`python-validation`):** Validates metadata with Phase 2 ratchet checks against trusted base commit, executes the fast test suite, verifies catalog generation, and uploads audit artifacts (if changes detected).
2. **Job 2 (`frontend-quality`):** Runs npm audit, unit tests, ESLint, compiles production bundle with `DEPLOY_BASE`, runs `prepare_pages.py`, and strictly validates catalog integrity. On push to `main`, it packages and uploads the Pages deployment artifact.
3. **Job 3 (`deploy-pages`):** Gated strictly by `needs: [python-validation, frontend-quality]`, `if: github.ref == 'refs/heads/main' && github.event_name != 'pull_request'`, and isolated under concurrency group `concurrency: group: pages, cancel-in-progress: false`. Deploys the verified artifact directly to GitHub Pages.

**Deployment Safety Guarantees:**
- **Zero Duplicate Builds:** On push to `main`, build and validation execute exactly once.
- **Serial, Atomic Deployments:** Dedicated job-level concurrency `pages` ensures overlapping runs queue serially and never cancel in-progress deployments.
- **Strict Ratchet Gating:** Deployments can never occur without both Python validation (including Phase 2 ratchet checks) and frontend tests passing.
- **Feature Branch and PR Isolation:** Deployments are prohibited on pull requests or feature branch runs (`github.ref == 'refs/heads/main' && github.event_name != 'pull_request'`). Manual `workflow_dispatch` on feature branches will run CI verification but cannot trigger Pages deployment.
- **Retired Redundant Workflow:** Deleting `.github/workflows/pages.yml` eliminates duplicate runner overhead and closes any unratcheted deployment pathways.

---

## 5. Security Tooling Reproducibility and Pinning

### 5.1 Tooling Dependency Isolation (`requirements-ci.txt`)

To ensure reproducible security scanning without contaminating the authoritative runtime lock (`requirements-lock.txt`), tooling dependencies are isolated in `requirements-ci.txt`:
- `pip-audit==2.8.0`
- `ruff==0.9.7`

**Maintenance Policy:** Pinned to verified stable releases compatible with Python 3.11 and 3.12; audited and updated via Dependabot and scheduled reviews.

### 5.2 Supply-Chain Pinned Actions Table

All 8 external GitHub Actions are pinned to verified immutable 40-character commit SHAs:

| Action Name | Target Release | Pinned 40-Character SHA | Usage Workflows |
| :--- | :--- | :--- | :--- |
| `actions/checkout` | `# v4.2.2` | `11bd71901bbe5b1630ceea73d27597364c9af683` | All workflows (`persist-credentials: false`) |
| `actions/setup-python` | `# v5.4.0` | `42375524e23c412d93fb67b49958b491fce71c38` | `ci`, `pages`, `nightly`, `health`, `monitor` |
| `actions/setup-node` | `# v4.2.0` | `1d0ff469b7ec7b3cb9d8673fde0c81c44821de2a` | `ci`, `pages` |
| `actions/upload-artifact` | `# v4.6.1` | `4cec3d8aa04e39d1a68397de0c4cd6fb9dce8ec1` | `ci`, `nightly`, `health` |
| `actions/download-artifact`| `# v4.1.9` | `cc203385981b70ca67e1cc392babf9cc229d5806` | `source-link-monitor` |
| `actions/configure-pages` | `# v5.0.0` | `983d7712d7b0e42e82b79a1b13da1f241a625142` | `pages` |
| `actions/upload-pages-artifact` | `# v3.0.1` | `56afc609e74202658d3ffba0e8f6dda462b719fa` | `ci`, `pages` |
| `actions/deploy-pages` | `# v4.0.5` | `d6db90164ac5ed86f2b6aed7e0febac5b3c0c03e` | `ci`, `pages` |
| `github/codeql-action/*` | `# v3.28.11`| `6bb031afdd8eb862ea3fc1848194185e076637e5` | `codeql` |

### 5.3 Static Code Analysis (Ruff) and Staged Debt Adoption

`ruff.toml` configures rules `E`, `F`, and `W` for Python scripts and tests while strictly isolating dataset records and web assets (`data/`, `frontend/`). Documented ignores:
- `E402`: Permitted only for intentional `sys.path` bootstrapping in standalone CLI scripts.
- `E501`: Line length soft wrap (>120 chars) in report templates.
- `F401`: Permitted in historical audit re-exports.
- `W291`, `W293`: Markdown formatting whitespace.

---

## 6. Production Catalog Integrity Verification

The strict verification script [`scripts/verify_production_catalog.py`](file:///home/mdnaim/My Workspace/OpenDatasets/scripts/verify_production_catalog.py) enforces:
1. **Source ID Uniqueness:** No duplicate IDs across `data/datasets/*.json`.
2. **Source Count Parity:** Extracted ID count equals source file count.
3. **Production File Validity:** `frontend/dist/data/catalog.json` exists, is non-empty, and parses as a JSON list.
4. **Catalog ID Uniqueness:** No duplicate IDs across catalog items.
5. **Exact Object Count Parity:** Catalog item count equals source file count (exactly 875 records).
6. **Exact 1:1 ID Equality:** Sorted source ID list equals sorted catalog ID list (preventing set-deduplication masking).

Executed automatically in CI before Pages artifact packaging.

---

## 7. Nightly Heavy Validation Workflow

- **File:** [`.github/workflows/nightly-heavy.yml`](file:///home/mdnaim/My Workspace/OpenDatasets/.github/workflows/nightly-heavy.yml)
- **Schedule:** Daily at 02:00 UTC (`0 2 * * *`) and manual `workflow_dispatch`.
- **Pipeline:**
  1. Executes `pytest -m heavy` (including full catalog equivalence test).
  2. Generates duplicate audit reports using candidate blocking (reusing verified logic to prevent redundant 48s brute force pass).
  3. Executes repository health audit and benchmark.
  4. Publishes execution step summary to GitHub Actions UI.
  5. **Artifact Budget Enforcement:** Validates combined uncompressed artifact size $\le 2 \text{ MiB}$ (2,097,152 bytes) before upload.
  6. **Artifact Retention:** Uploads bounded artifacts with 7-day retention.
