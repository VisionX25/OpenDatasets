# OpenDatasets — Infrastructure Phase 5: Scientific Pre-Merge Automation & Metadata Drift Detection

- **Tracking Issue:** #89 (Related to #65)
- **Authoritative Base Commit:** `d2a80ebc471bccb88a56449ec380e3b61f36fdd1`
- **Status:** Implemented

---

## 1. Architecture Overview

Phase 5 introduces two complementary, security-isolated automation pipelines:

1. **Pre-Merge Scientific PR Review (`CI` + `Scientific PR Review Comment Publisher`)**:
   - **Unprivileged Evaluation (`ci.yml`)**: Runs on `pull_request` with `permissions: contents: read` and `persist-credentials: false`. Executes immutable change detection, schema/ratchet validation, bounded URL validation, authoritative DOI verification, and incremental semantic duplicate screening. Produces bounded JSON and Markdown artifacts (`<= 2 MiB`, 7-day retention).
   - **Trusted Comment Publication (`pr-review-comment.yml`)**: Runs on `workflow_run` (`workflows: ["CI"]`, `types: [completed]`) using **only trusted default-branch (`main`) code**. Downloads the untrusted audit artifact, validates workflow run identity, repository identity, PR association, and head SHA via the GitHub API, prevents stale runs from overwriting newer reviews, sanitizes Markdown, and updates a single sticky PR comment.

2. **Scheduled Metadata Drift Monitor (`metadata-drift-monitor.yml`)**:
   - **Unprivileged Detection (`detect-drift`)**: Runs nightly (`cron: '30 4 * * *'`) or via `workflow_dispatch` with `contents: read`. Pulls persistent rotation state (`drift-state.json`) from the `monitoring-state` branch, inspects a bounded rotating batch (`batch_size=15` across 70 catalog targets, completing full rotation every 5 nights), and uploads non-hidden reports (`<= 2 MiB`, 7-day retention).
   - **State Persistence & Rolling Issue (`persist-and-report`)**: Protected by an explicit default-branch guard (`github.ref == refs/heads/main`). Validates downloaded JSON artifacts as untrusted data, reconciles `drift-state.json` onto `monitoring-state` without force-pushing or overwriting `state.json`, and updates a single rolling GitHub issue identified by `<!-- opendatasets-metadata-drift-rolling-issue -->`. Authoritative dataset files are **never** modified automatically.

---

## 2. Change Detection & Scientific Field-Level Diff

Implemented in `scripts/pr_change_detector.py`:
- Compares immutable Git commit references (`--base-sha` vs `--head-sha`), never mutable remote branch names.
- Fails conservatively (`GitHistoryError`) if required Git history is missing rather than silently skipping checks.
- Detects `added`, `modified`, `deleted`, and `renamed` dataset records under `data/datasets/`.
- Computes structured field-level diffs across identity (`id`, `slug`), descriptive metadata (`name`, `description`, `publisher`), taxonomy (`modalities`, `tasks`, `tags`, `languages`), licensing (`license`, `commercial_use`, `status`), quantitative metadata (`sample_count`, `breakdown`), links (`homepage_url`, `source_references`, `publisher.url`, `license.url`, `citation.paper_url`), citations (`citation.doi`), dates, and verification provenance.
- Classifies changes into: `formatting_only`, `mechanical_normalization`, `scientific_metadata`, `sensitive_identity`, and `potentially_destructive`.

---

## 3. Scientific Review Severity Policy

Implemented in `scripts/pr_scientific_review.py`:

| Severity | Blocking? | Categories |
| :--- | :---: | :--- |
| **Blocking** | **Yes** | `invalid_schema`, `unauthorized_baseline_expansion`, `duplicate_dataset_id_or_slug`, `unsafe_url` (SSRF), `invalid_url`, `invalid_doi_syntax`, `missing_git_history` |
| **Review Required** | No | `confirmed_missing_url` (404/410), `access_restricted_url` (403), `authentication_required_url` (401), `doi_not_found`, `doi_metadata_mismatch`, `datacite_only_doi`, `potential_semantic_duplicate`, `sensitive_identity_change`, `potentially_destructive_change`, `uncertain_licensing_or_claims` |
| **Inconclusive** | No | `temporarily_unavailable_url` (5xx/timeout), `rate_limited_url` (429), `inconclusive_url`, `crossref_unavailable`, `rate_limited_doi`, `inconclusive_doi` |

**Design Principle:** External service outages, rate limits, or authentication walls never falsely block a PR or get misclassified as successful scientific verification.

---

## 4. URL Verification & SSRF Prevention

Implemented in `scripts/pr_url_validator.py` (reusing `build_safe_opener` and `create_safe_connection` from `scripts/audit_source_links.py`):
- Checks **added and changed URLs only** (never re-scans the full 875-dataset catalog on every PR), deduplicated across fields.
- **SSRF & Network Security**:
  - Allows `http` and `https` only; rejects embedded credentials (`user:pass@`).
  - Blocks loopback, RFC1918 private, link-local, cloud metadata (`169.254.169.254`, `metadata.google.internal`, `metadata.azure.com`), reserved, multicast, unspecified, IPv4-mapped IPv6 (`::ffff:...`), and single-label internal hostnames.
  - Validates resolved IPv4/IPv6 addresses before connection AND at socket connect time (`create_safe_connection`) to mitigate DNS rebinding / TOCTOU.
  - Disables ambient proxy hijacking (`ProxyHandler({})`).
  - Revalidates every redirect destination up to 5 hops.
  - Uses `HEAD` with bounded `GET` fallback (`Range: bytes=0-1023`, max 64 KiB response) when servers return 403/405/501.
- **Outcomes:** `reachable`, `redirected`, `authentication_required`, `access_restricted`, `rate_limited`, `temporarily_unavailable`, `confirmed_missing`, `invalid_url`, `unsafe_url`, `inconclusive`.

---

## 5. DOI Verification

Implemented in `scripts/pr_doi_validator.py`:
- Normalizes DOIs via `normalize_doi` and checks `10.xxxx/...` syntax.
- Queries `doi.org/api/handles/{doi}`, Crossref (`api.crossref.org/works/{doi}`), and DataCite (`api.datacite.org/dois/{doi}`) through the SSRF-safe opener.
- Compares title, authors, year, publisher, and resource type leniently (token overlap & fuzzy ratio, recognizing that dataset citations legitimately reference papers whose titles differ from dataset names).
- **Outcomes:** `valid_doi`, `invalid_doi_syntax`, `doi_not_found`, `metadata_mismatch`, `crossref_unavailable`, `datacite_only_doi`, `rate_limited`, `inconclusive`.

---

## 6. Incremental Semantic Duplicate Screening

Implemented in `scripts/pr_duplicate_screener.py`:
- Reuses `generate_candidate_pairs`, `evaluate_candidate_pair`, and `classify_candidate_pair` from `scripts/audit_semantic_duplicates.py`.
- Evaluates only candidate pairs involving at least one affected dataset record against the full catalog and each other, guaranteeing zero evaluations of unrelated unchanged pairs while preserving 100% equivalence with the affected subset of the brute-force reference output.

---

## 7. Trust Boundaries & Sticky-Comment Security

Implemented in `scripts/publish_pr_comment.py` and `.github/workflows/pr-review-comment.yml`:
- PR evaluation runs unprivileged (`contents: read`, no `pull_request_target`, no secret exposure).
- Comment publication runs in a separate `workflow_run` job checking out **only** `main`, serialized per PR (`cancel-in-progress: false`), verifying workflow `path` (`.github/workflows/ci.yml`), workflow `name`, repository `id` and `full_name`, `event == 'pull_request'`, `status == 'completed'`, and fork-safe PR association.
- **Pre-Extraction Archive Validation:** Inspects artifact metadata via GitHub API before downloading, enforces `<= 2 MiB` compressed and uncompressed limits, rejects unexpected files, path traversal, symlinks, duplicate entries, and decompression bombs.
- **Trusted Template Rendering:** Untrusted Markdown from the artifact is **never** published directly. Instead, `pr-scientific-review.json` is validated against a strict bounded schema and rendered using a trusted default-branch template with escaped fields, neutralized `@mentions`/HTML/links/images/headings, and an explicit disclaimer that automated findings are not independent scientific certification.
- **Stale Run & Race Protection:** Verifies `pr.state == 'open'` and `workflow_run.head_sha == pr.head.sha` both at start and immediately before `PATCH`/`POST` comment mutation, updating only the `github-actions[bot]`-owned sticky comment (`<!-- opendatasets-scientific-premerge-review -->`).

---

## 8. Metadata Drift Workflow & Resource Limits

Implemented in `scripts/detect_metadata_drift.py` and `scripts/publish_drift_issue.py`:
- Supports **Hugging Face** (`/api/datasets/{repo_id}`) and **Zenodo** (`/api/records/{id}`).
- Uses deterministic rotating batches (`batch_size=15` nightly at `04:30 UTC`, `max_runtime=300s`, `concurrency=3`, host rate-limiting) persisted in `drift-state.json` on `monitoring-state` via 3-way conflict-reconciled pushes (`sync_drift_state_push`) that preserve `state.json` from `source-link-monitor.yml`.
- Distinguishes `initial_observation` from `confirmed_change` and preserves unresolved findings across transient `temporarily_unavailable` / `rate_limited` / `inconclusive` probes.
- **Global Budgets:** URL checks capped at `max_urls=50`, `max_total_requests=120`, `max_runtime=60s`; DOI checks capped at `max_dois=25`, `max_total_requests=75`, `max_runtime=45s`; combined CI audit + review artifacts strictly `<= 2 MiB` with 7-day retention; default pytest `<= 30s`. Note: socket connect/read timeouts (`8.0s`) are per-operation and streaming bodies are capped at `64 KiB` (not hard OS-level `SIGALRM` interrupts).

---

## 9. Local Execution Commands

```bash
# Run scientific pre-merge review locally against main (skipping live network)
.venv/bin/python3 scripts/pr_scientific_review.py \
  --base-sha "$(git merge-base main HEAD)" \
  --head-sha HEAD \
  --skip-network \
  --output-dir /tmp/pr-review

# Run incremental duplicate screening for a specific dataset
.venv/bin/python3 scripts/pr_duplicate_screener.py --affected-id human-eval

# Run Phase 5 regression tests
.venv/bin/pytest tests/test_pr_*.py tests/test_publish_pr_comment.py tests/test_metadata_drift.py
```

---

## 10. Automated vs. Human Scientific Review

- **Established Automatically:** JSON schema conformance, legacy ratchet monotonicity, ID/slug uniqueness, SSRF safety, HTTP reachability, DOI syntax and registry existence, and lossless duplicate candidate surfacing.
- **Requires Human Scientific Review:** Assessing whether a dataset citation's paper truly describes the dataset, resolving license/commercial-use ambiguities, distinguishing legitimate benchmark versions/subsets from true duplicates, verifying gated/401/403 sources, and deciding whether upstream provider drift warrants updating catalog metadata.

---

## 11. Failure Handling & Post-Merge Verification

- **Failure Handling:** Transient external errors (5xx, 429, DNS, Crossref outages) are classified as `inconclusive` and do not block PR merges. Comment publication failures are logged without altering CI blocking status.
- **Post-Merge Verification Commands (after merging to `main`):**
  ```bash
  # 1. Exercise nightly drift monitor and rolling issue creation/update on main
  gh workflow run metadata-drift-monitor.yml --ref main -f batch_size=5 -f max_runtime=120
  gh run list --workflow metadata-drift-monitor.yml -L 3
  git fetch origin monitoring-state && git ls-tree --name-only origin/monitoring-state

  # 2. Exercise changed-dataset CI review + trusted workflow_run sticky comment on a temporary test PR
  gh run list --workflow "Scientific PR Review Comment Publisher" -L 3
  ```
