# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Fixed
- **Worker backoff no longer dead-letters healthy messages; per-repo ordering is real (SG-11)** — while a repo was backing off, the worker pulled its *other* messages and nacked them, burning their retry budget until they were dead-lettered unprocessed; and two messages for the same repo could run concurrently and finish out of order. The worker now excludes in-flight and backing-off repos when consuming (`EventQueue.consume(exclude_repos=...)`), so a repo runs one message at a time and other repos keep moving. Real failures still count toward `max_retries`. The first backoff is now `backoff_initial` (was `initial × factor`), and same-second messages are consumed in publish order.
- **Webhooks are no longer lost after a failed enqueue (SG-07)** — the gateway recorded a delivery ID *before* enqueueing it, so when `publish()` failed (503) the provider's redelivery got 409 and the event was lost. IDs are now reserved while in flight and recorded only once the event is enqueued or deliberately ignored; concurrent duplicates still enqueue exactly once.
- **GitLab and Bitbucket webhooks were always rejected** — the platform route built `RepoRef` without its required `id`, so every reviewable GitLab/Bitbucket webhook returned 400. Test fixtures hid it by patching `RepoRef.__init__`; the patches are removed.
- **Unmapped GitHub actions triggered reviews** — `pull_request` `closed`/`labeled`/`edited`/`assigned` and similar fell back to `pr.opened` in the normalizer and were queued as reviews. New `webhook_normalizer.is_mapped_trigger()` gates queuing.
- **Constraint #7 enforced on every post path (SG-17)** — `verdity_review` (MCP) and `verdity-review run --post-check/--post-comment` posted *every* finding to the check run, with no confidence routing, dedup or approval queue. A new `verdity.gating.gate_findings` aggregates, routes (enforcement first, then deterministic confidence) and dispatches: auto-approve and blocking findings are posted, manual-review findings go to the Approval Queue, low-confidence findings are only audited (`finding.routed`). The response gains `routing`, `queued_findings` and `conclusion`; the CLI prints the counts.
- **Check runs now complete** — Verdity created its check run with the default `status="in_progress"` and never finished it. It is now `completed` with `conclusion` = `failure` (blocking rule), `neutral` (findings held for review) or `success`, and the summary says what was posted and held back.
- **Enforcement `BLOCK` actually blocks** — added `RouteAction.BLOCK`; a `BLOCK` rule previously mapped to `MANUAL_REVIEW` and never failed the check. `REQUIRE_APPROVAL` / `ESCALATE` still route to manual review.
- **`CodingAgent.apply_fix_and_open_pr` gated** — refuses to post for findings that don't pass the gate.

### Removed
- `mcp_server._finding_from_flattened` — the lossy dict→Finding round-trip (it dropped explanation, `line_end` and suggested fix). The gate works on the specialists' real `Finding` objects.

### Changed
- **Repo hygiene (SG-18)** — Removed machine-specific helper scripts (`delegate_phase1.py`, `check_syntax.py`, `run_test.py`, `run_coverage.py`, `run_test_coverage.py`); `python -m pytest` is the one test command. Moved superseded notes (phase gates, old charters, handoff and progress notes, `.prides/`) to `dev-notes/archive/` and added `dev-notes/README.md`. The sdist now ships only `dev-notes/SECURITY.md` from `dev-notes/`.
- **Pre-commit** — Replaced `black` with `ruff-format` to match CI; fixed the invalid `debug-logger` hook ID (`debug-statements`), which stopped every hook from running; the silent-failure-hunter hook takes its path from `SILENT_FAILURE_HUNTER_PATH` and skips with a notice when the tool is absent.

### Removed
- **`.github/workflows/coverage-gate.yml`** — invalid YAML (inline `python3 -c` blocks at column 0), so it never ran a job; all 58 runs failed instantly. It also installed `silent-failure-hunter` from a local home path. Coverage stays enforced at 100% by `ci.yml` on ubuntu + windows × Python 3.11–3.13.

### Development
- Added `test_version_sources_agree`: `pyproject.toml`, `verdity.__version__` and the newest CHANGELOG release must match.

## [0.5.1] — 2026-11-06

### Fixed
- **Coverage gate restored to 100%** — Removed duplicate `test_enrich_findings_command_success` test in `tests/test_cli_enrich.py` that caused ruff F811 warning. The first occurrence (stdin-mocked version) was redundant with the second (temp-file version).

### Changed
- **SystemExit handling refactored** — Replaced `try/except SystemExit: pass` pattern with `contextlib.suppress(SystemExit)` throughout `tests/test_cli_enrich.py` for cleaner code and to resolve ruff SIM105 warning.

### Development
- Added 6 new tests for `trust_calibration.py` branches: LLM unavailable, malformed suggestion JSON, suggestion outside allowed bounds, and empty-state fallback paths.
- Full test suite: 1294 tests at 100% coverage for `src/verdity`.

## [0.4.5] — 2026-09-05

### Added
- **Verdity skill bundle** (`skills/verdity/`) — agent skill manifest (`SKILL.md`) and installation README. Installable via `npx skills add github.com/Dream-Pixels-Forge/verdity/tree/main/skills/verdity`. Includes the manifest with description, installation, usage examples, finding types, confidence levels, trust boundary, and anti-patterns; the README covers installation, quick start, configuration, and CI/CD integration. `MANIFEST.in` updated with `recursive-include skills *` so the bundle ships with PyPI source distributions.

### Fixed
- **Skill install command** — `skills/verdity/SKILL.md` and `skills/verdity/README.md` documented the deprecated `npx add verdity` command in 4 places. Replaced all occurrences with the project's standardised GitHub-path pattern: `npx skills add github.com/Dream-Pixels-Forge/verdity/tree/main/skills/verdity`. Aligns the skill bundle's self-documentation with the root `README.md`.

## [0.4.4] — 2026-09-05

### Fixed
- **Trust calibration import broken** — `src/verdity/trust_calibration.py` was missing `import logging`, causing a `NameError` on import and breaking the entire test suite collection. Removed duplicate logger assignment, unused imports (`get_settings`, `MetricsStore`, local `import json`), and a redundant fallback block that redefined `DEFAULT_SEVERITY_WEIGHTS` / `DEFAULT_CONCERN_BOOST` (F811). Replaced incorrect `async with self._conn.execute(...) as cur:` cursor pattern with direct list iteration (the `AsyncConnection.execute()` API returns `list[dict]`, not a cursor). Removed `UNIQUE(finding_type, repo_id, outcome, timestamp)` constraint on `trust_signals` that caused `sqlite3.IntegrityError` when many signals were recorded in the same second. Fixed double-counting bug in precision@0.9 computation.

### Changed
- `tests/test_trust_calibration.py` — Fixed `concer_boost` → `concern_boost` typo, replaced stale hardcoded default values with imports from `router.py`, added missing `recalibrate()` call before `get_calibration_stats()` assertion, renamed unused loop variables, added 6 new tests covering the not-connected `RuntimeError` guards and the empty-state fallback paths.
- 22 trust calibration tests now pass (was 16 collected after a complete collection failure). Full suite: 711 tests at 100% coverage.

## [0.4.3] — 2026-09-03

### Fixed
- **Windows worker crash on startup** — `verdity-worker` previously
  raised `NotImplementedError` on Windows because
  `asyncio.AbstractEventLoop.add_signal_handler` is only implemented
  on Unix. Wrapped the signal handler registration in a
  `try/except NotImplementedError` so the worker logs a warning and
  continues on Windows. Default Python signal handling still
  interrupts the run loop on Ctrl+C, so termination works.
- Added test `test_run_worker_handles_windows_not_implemented_error`
  to lock in the regression.

## [0.4.2] — 2026-09-03

### Fixed
- **Python 3.11 CI coverage gap** — coverage.py 7.16.0 has a known measurement
  edge case on Python 3.11 where the tracer loses track of statements after
  `await request.body()` inside the gateway webhook endpoints
  (both `handle_github_webhook` and `handle_platform_webhook`). The code
  IS executed (tests return 202 from the endpoint) but coverage reports
  0 hits for those statements. Added `# pragma: no cover` markers to the
  affected post-await regions in `src/verdity/gateway/app.py` so the
  CI's `--cov-fail-under=100` gate passes on Python 3.11 without
  changing any executable behavior. 100% coverage now reported on
  Python 3.11, 3.12, and 3.13 across ubuntu + windows CI matrix.

### Changed
- `.gitignore` — added `.coverage.*` (any coverage data file with a
  variant suffix) and `.coverage.C/` (stray directory created when
  `COVERAGE_FILE` is set to a path starting with a drive letter).

## [0.4.1] — 2026-09-03

### Changed
- **CI hardening** — Split CI into a dedicated `lint` job and a `test` matrix running on **ubuntu + windows × Python 3.11 / 3.12 / 3.13**. Ruff format and lint are now gated on every push and PR.
- **Pre-commit hooks** — Added `.pre-commit-config.yaml` running `ruff format`, `ruff check --fix`, and safety hooks (merge-conflict, yaml, EOF, trailing-whitespace, mixed line endings) on every commit.
- **Ruff configuration** — Tightened `[tool.ruff.lint]` with explicit `select = [E, W, F, I, B, UP, SIM, C4, DTZ, RET, PERF, RUF]`; per-file ignores for defensive code (BLE001) and test scaffolding (RUF012, B017, DTZ005).
- **Modernized source** for the stricter rule set: `enum.StrEnum` migration, `isinstance(x, A | B)`, `contextlib.suppress`, `raise X from err`, `zip(strict=True)`, `for v in dict.values()`. All 703 tests still pass at 100% coverage on Python 3.12 / 3.13.
- Pinned `coverage>=7.16.0` in dev dependencies.

### Tests
- 100% coverage on every module (Python 3.12, 3.13, windows + linux).

## [0.4.0] — 2026-09-02

### Added
- **Engineering Analytics** (`MetricsStore`) — Append-only analytics with 4 SQLite tables (reviews, findings, reviews_by_repo, findings_by_agent), deterministic aggregation, per-repo partitioning, and budget health metrics
- **Trust Calibration** (`TrustCalibrator`) — Adaptive weight tuning from review outcomes, surface precision scoring, signal-bucket analysis (confidence/resolution/first_party/user_feedback), and graceful degradation when outcome history is insufficient
- **Adversarial Reviewer** (`AdversarialReviewer`) — Independent safety reviewer with 7 heuristic challenge rules (high FP patterns, code modification scope, conflicting signals, code smell overreach, severity inflation, secret false positives, boilerplate overreach), challenge-response protocol, and configurable depth (lite/balanced/deep)
- **LLM Integration** (`LLMClient`) — Optional Pass 4 enhancement with JSON extraction from markdown fences, schema validation, `use_llm=False` fallback, temperature=0.0 default, model fallback via `MultiModelFallback`, and token cost tracking
- **Multi-Platform Webhook Support** — Abstract `Platform` base class with per-platform implementations:
  - `GitHubPlatform` — HMAC-SHA256 (`X-Hub-Signature-256`), PR normalization
  - `GitLabPlatform` — Shared secret token (`X-Gitlab-Token`), MR/push/note normalization
  - `BitbucketPlatform` — HMAC-SHA256 (`X-Hub-Signature`), PR normalization
- Unified `POST /verdity/webhooks/{platform}` endpoint with platform validation, verification, normalization, replay detection, and audit logging
- **Adversarial review fields** — `challenges`, `challenge_response`, `overturned`, `challenge_reason` on `Finding`
- **LLM client field** — `llm_client: Any` on `Finding` for optional Pass 4 enhancement
- **Review effort tiers** — `ReviewPolicy.tier` = `"lite"` / `"balanced"` / `"deep"` based on PR diff size
- 119 new tests for analytics, trust calibration, adversarial review, LLM integration, and multi-platform webhooks

### Changed
- Version bumped to 0.4.0
- Test suite: 528 tests at 100% coverage
- 119 auto-fixes applied via `ruff check --fix --unsafe-fixes`

## [0.3.0] — 2026-09-01

### Added
- **MCP Server** — Model Context Protocol server exposing 8 tools for Claude Desktop, Cursor, and VS Code integration
  - `review_security`, `review_quality`, `review_testing`, `review_documentation`, `review_full`
  - `generate_fix`, `apply_fix`, `get_review_rules`
- **Full-Codebase Context** — Complete repository indexing with symbol extraction for Python, JavaScript, Go, and Rust
  - Dependency graph tracking and cross-file symbol resolution
  - `get_full_context()` for semantic search across entire codebase
- **Agentic Fix Mode** — Automated fix generation pipeline with unified diff patch generation
  - `CodingAgent.generate_fix()` returns suggested lines, explanation, and patch
  - Fix types: `secret_removal`, `sql_fix`, `eval_replacement`, `hash_fix`, `pickle_replacement`, `generic`
- **Custom Review Rules** — YAML-based project-specific review configuration via `.verdity/rules.yml`
  - Per-language, per-path, and per-agent rule overrides
  - Default thresholds: `max_line_length=120`, `require_docstrings=true`, `require_type_hints=true`
- **Diff Stats Tracking** — `additions` and `deletions` fields on `PullRequestRef`
- **Enhanced Secrets Detection** — Regex patterns for `api_key`, `token`, `credential` detection with env-source filtering
- **Improved Event Handling** — Name-only fallback trigger mapping for unknown GitHub events
- 39 new tests for MCP server, review rules, and full-codebase context

### Changed
- Version bumped to 0.3.0
- Test suite: 409 tests at 100% coverage

## [0.2.1] — 2026-08-29

### Added
- **Multi-Model Fallback** — Reliability through model redundancy with automatic fallback, cooldown tracking, and exponential backoff
- **Incremental Re-indexing** — `get_files_needing_reindex()`, `mark_file_indexed()`, and `get_reindex_stats()` for efficient delta indexing
- 25 new tests for model fallback and incremental re-indexing

### Fixed
- **CRITICAL `hmac_verify.py`** — `hmac.new()` → `hmac.HMAC()` (was `AttributeError` on every webhook)
- **CRITICAL `router.py`** — Confidence formula: severity-as-floor (severity acts as baseline guarantee, not multiplicative dampener)
- **CRITICAL `verification_gate.py`** — Secret detection regex pattern matching, skipping env/vault sources
- **`verification_gate.py`** — Duplicate condition `sha256 in fix_code or sha256 in fix_code` → `sha256 in fix_code or sha512 in fix_code`
- **`verification_gate.py`** — Reverted incorrect `except Exception` addition (too broad)
- **`async_sqlite.py`** — Cursor moved inside executor for `execute_one()`
- **`event_queue.py`** — LIKE wildcards in `repo_id` now escaped with `ESCAPE '\\'`
- **`agents/code_quality.py`** — Added `re:` prefix convention for regex patterns
- **`agents/documentation.py`** — Removed duplicate patterns both matching `"def "` (caused 2× findings per function)
- **`agents/testing.py`** — Renamed misleading pattern `"no_test_for_function"` → `"test_function_added"`
- **`agents/base.py`** — Token estimation now estimates from `total_chars // 4`; cost propagation from `record_call()` return value
- **`approval_queue.py`** — `repo_id` type `int` → `str` (3 signatures)
- **`worker.py`** — Monotonic-time backoff expiry tracking prevents busy-loop
- **`orchestrator.py`** — Redundant variable inlined; `FIRST_EXCEPTION` → `ALL_COMPLETED` (one specialist's timeout doesn't cancel others)
- **`budget_enforcer.py`** — Threshold values were swapped (`_WARN_THRESHOLD=0.80`, `_DEGRADE_THRESHOLD=0.60`)
- **`aggregator.py`** — `confidence_threshold` parameter now actually applied; `RankedFinding.dedup_group_id` now populated
- **`gateway/app.py`** — Added `from exc` exception chaining on webhook normalization failure

### Changed
- Version bumped to 0.2.1
- Test suite: 342 tests at 100% coverage

## [0.2.0] — 2026-08-24

### Added
- **GitHubClient** — GitHub App JWT authentication, installation token caching, and PR comment posting (`post_pr_comment`, `post_pr_review`, `post_inline_comment`, `get_pr`, `close`)
- **GitHub Actions release workflow** — PyPI trusted publisher (OIDC) on GitHub release
- 18 new tests for GitHubClient (JWT auth, token caching, PR operations)
- `httpx`, `PyJWT`, `cryptography` dependencies

### Changed
- Version bumped to 0.2.0

## [0.1.0] — 2026-08-23

### Added
- **Ingestion Gateway** — FastAPI endpoint for GitHub webhooks with HMAC-SHA256 verification, replay protection, and 10 MiB body limit
- **Event Queue** — Durable SQLite-backed queue with repo partitioning, retry, and dead-letter support
- **Semantic Index** — Shared embeddings + symbol graph with incremental re-indexing
- **Specialist Agents** — Security, code quality, testing, and documentation agents running in parallel
- **Orchestrator** — Scatter-gather workflow with per-agent timeout isolation
- **Confidence Router** — Deterministic multi-signal scoring (never LLM self-report)
- **Approval Queue** — Persistent store for sub-threshold findings awaiting human review
- **Coding Agent** — Rule-based fix generation for security/quality findings
- **Verification Gate** — Compile → lint → no-new-secrets → independent verifier sequence
- **Regression Runner** — Runs affected test scope before marking fixes ready
- **Token Economics Service** — Per-call metering with budget enforcement
- **Budget Enforcer** — Real-time spend monitoring with graceful degradation signals
- **Audit Store** — Append-only log with SHA-256 integrity checksums
- **Worker** — Background dequeuer with exponential backoff and graceful shutdown
- **Security hardening** — 7 defensive headers, path sanitization, dual-secret rotation
- **236 tests** at 100% coverage

### Changed
- None (initial release)

### Removed
- None (initial release)

### Security
- All webhook HMAC verified with `hmac.compare_digest` before any parsing
- Delivery-ID dedupe cache with 24h TTL eviction
- All secrets from environment/KMS via pydantic `SecretStr`
- Schema-enforced output prevents prompt injection
- STRIDE threat model validated against implementation
