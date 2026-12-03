# Changelog

All notable changes to Second Look. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/): while on `0.x`, a minor bump may change
configuration or the database schema (migrations are always additive and run automatically).

## [Unreleased]

## [0.7.0] - 2026-12-03

### Added
- MIT licence.
- **Coverage gate for more runners**: jest and vitest (TypeScript included, through source maps) and Maven
  (JaCoCo). A passing test there now also has to reach the suspected lines.
- **Existing tests for JavaScript and TypeScript** (jest, vitest, mocha), alongside Python and Go.
- **New type errors, without a model**: `tsc`, `go vet` and `mypy` run on both branches; errors the change
  introduces on changed lines are posted as confirmed (`type_checks`).
- **One-command install on Fly.io**: `./deploy/fly-deploy.sh <app>` creates the app, Postgres, sandbox storage
  and secrets, deploys, and prints a setup link.
- **`/setup` creates the GitHub App in one click** (GitHub's app-manifest flow): permissions, events and the
  webhook are filled in, and the App's credentials are stored in the database, so nothing is copied by hand.
  Protected by the dashboard token.

### Changed
- The benchmarks page and README show the current version, compared on the same pull requests with the
  previous version and a simple baseline, in plain terms.

### Fixed
- Java: dependency setup now fetches surefire's test-framework provider, so offline test runs of JUnit 5
  projects start.

## [0.6.0] - 2026-11-19

Evidence over opinion. On a 39-PR sample, against 0.5.0 on the same pull requests: precision 60% → 70%, false
comments per clean PR 0.27 → 0.13, the same share of bugs found, and lower cost per review. Replaying the main
run's stored tests showed why: 40% of the tests that "refuted" a suspicion never ran the suspected code, and
a third of the suggested fixes that could be checked didn't make the failing test pass.

### Added
- **A passing test must reach the code.** Every test run records which lines of the suspected file executed
  (Python, Go, plain Node). A test that passes without running the flagged lines no longer drops the
  suspicion: the retry is told why, and if no test reaches the code the result is inconclusive.
- **Fix checked.** For a proven bug, the suggested fix is applied and the proving test rerun. Comments say
  "Fix checked" when it passes; a fix that doesn't make the test pass is not offered.
- **Your own tests, on both branches.** Related existing Python tests and the tests of changed Go packages run
  on the pull request and on its base. A test that passes before and fails after is posted as a confirmed bug,
  without a model (`existing_tests`).
- **More checks without a model**: Go and JavaScript files the change leaves unparseable, and Python names the
  change uses without defining or importing them (pyflakes), only where the base was fine.
- **Before and after.** The model sees each changed function as it was before the pull request.
- **Learns from your team.** Unproven comments of a kind a repository keeps dismissing are held back (proven
  ones still post); `ignore_categories` silences a kind entirely (`learn_from_feedback`).
- Options `double_check_refutations` (a second test before dropping a suspicion) and `explore` (a probe script
  before the test).
- `python -m bench.evidence` replays a run's stored tests to measure these, with no model calls.
- **Syntax check without a model**: a pull request that leaves a Python file unparseable (for example, function
  bodies replaced by `# ... rest unchanged` placeholder comments) gets a confirmed comment with the parser error.
  Only failures the pull request introduces are reported; no false alarms on the 202 Python pull requests of the
  benchmark. While a changed Python file doesn't parse, no tests are written for Python suspicions, since they
  could only hit the same import error. Turn off with `static_checks: false`.
- **Suspicions that weren't posted** are listed, collapsed, in the review summary, with the reason each was held
  back (not proven and below the confidence bar, over the comment limit, ...). Turn off with `show_unproven: false`.
- **`secondlook suggest-config`** drafts the sandbox section of `.secondlook.yml` from your `docker-compose.yml`:
  database, cache and queue services with readiness checks, plus the environment variables your app uses to reach
  them. When tests were inconclusive and such services exist but aren't configured, the review summary says so.

### Fixed
- The dashboard no longer fails on a benchmark run that has no bug PRs scored yet.
- `bench.run --replay-of` kept the source run's empty `replay_of` setting and failed; predictions now keep the
  new evidence fields.

### Changed
- When a generated test fails only because it imported a package that isn't installed, the retry is told which
  module was missing and what the project declares as dependencies.

## [0.5.0] - 2026-11-17

Product release: GitHub Action, hosted sign-in and billing, test services, Java, and a posting policy chosen
from the completed GLM-5.3-Flash benchmark.

### Changed
- **Posting policy** (measured): bugs proven by a failing test are posted; suspicions refuted by a passing test
  are dropped; suspicions that couldn't be executed are posted only when the model's confidence is at least
  `unproven_min_confidence` (default 0.85). The skeptic review is now opt-in. On pull requests held out from
  tuning this raised precision from 57% to 62% and cut false comments per clean PR from 0.38 to 0.30, for 2.7
  points of recall, and saves one model call per untested suspicion (`bench/policy.py`).

### Added
- **GLM-5.3-Flash benchmark, complete**: 275 pull requests (53% of bugs found, 59% precision, 0.31 false comments
  per clean PR, $0.0027 per PR), a 275-PR no-execution ablation and a 39-PR no-context ablation, for $0.97 in
  total. Labelling sheet for unmatched comments in `bench/labels/sheet-glm.md`.
- `bench/policy.py`: replay posting policies over recorded candidates, with a held-out split; a test checks the
  replay reproduces the scored run.
- **GitHub Action mode** (`action.yml`, `secondlook action`): review pull requests from a workflow with no server
  or database. Comments are tracked through fingerprint markers, so re-runs edit and resolve instead of
  duplicating. Inputs for model, provider order, thresholds, spend cap and `fail-on`; outputs `findings`,
  `confirmed` and `cost_usd`; a job summary with every suspicion and its outcome.
- **Regression-test handoff**: reply `@second-look add test` to a confirmed comment and the test that proved the
  bug is committed to the pull request's branch (collaborators only; never pushed to forks or over existing
  files). Requires Contents write and the Pull request review comment event.
- **Test services**: `sandbox.services` in `.secondlook.yml` starts containers (Postgres, Redis, …) for each test run
  on a private *internal* Docker network, reachable by name with no route to the internet; `sandbox.env` sets
  test environment variables. The test-writing model is told what's available.
- **Java** (Maven and Gradle): dependencies resolved and tests compiled once per build file, test runs fully offline;
  Java methods are extracted for review context.
- **JavaScript/TypeScript setup**: npm, yarn or pnpm chosen from the lockfile; a strict install falls back to a
  tolerant one; the project's own `build` script runs so tests of build output work. Dependencies' install scripts
  still never run.
- **Deep review** (`deep_review: true`): a second, recall-focused pass hunts for boundary, error-path, null-handling
  and ordering bugs the first pass missed, without repeating what it already found. One extra model call; still
  gated by verification. Benchmark it with `bench.run --hunt`.
- **Sign in with GitHub** for the dashboard: GitHub OAuth through the App's own credentials, signed expiring
  session cookies (the user's token is used once and discarded), and every dashboard view, stat and review page
  scoped to the installations the user can access. `DASHBOARD_TOKEN` remains an operator view.
- **Onboarding**: signed-in users without an installation are walked through installing the app; new
  installations see a "waiting for your first pull request" state.
- **Plans and billing** (hosted mode): per-installation plans with a monthly private-repository review quota
  (public repositories are never limited), enforced before any model spend with a clear check-run message; Stripe
  checkout and a signature-verified, idempotent webhook (`STRIPE_SECRET_KEY`, `STRIPE_PRICE_TEAM`,
  `STRIPE_WEBHOOK_SECRET`). Inactive until configured.
- **Pricing page** on the website (Open source, Team early access, Self-hosted).
- Second Look reviews its own pull requests (`.github/workflows/second-look.yml`) once an `OPENROUTER_API_KEY`
  secret is set.

## [0.4.0] - 2026-11-17

Checkpoint release: product website and GLM-5.3-Flash support. The GLM benchmark run was still in
progress when this was cut (165 of 275 pull requests scored); its results here are partial.

### Added
- **GLM-5.3-Flash as the default model** through OpenRouter, with a provider chain chosen by measured cost per
  call (`scripts/provider_probe.py`): `wafer/us`, `tenstorrent/fp8`, `darkbloom/fp4`, `wafer/nvfp4`, `makora/fp4`,
  `novita/fp8`, `reka`, `streamlake/fp8`, `morph/fp8`, all of which enforce JSON-schema output.
- **Hard spend cap per process** (`OPENROUTER_BUDGET_USD`), from OpenRouter's billed cost, checked before every request.
- **GLM-5.3-Flash benchmark** (`make bench-glm`): main run on 275 pull requests plus paired ablations without test
  execution and without repository context. Partial in this release: 165 of 275 scored, ablations pending.
- **Product website** (`web/`, deployed on Vercel) with landing, benchmarks, docs and changelog pages. The benchmark
  page and the README results table are generated from scored results (`scripts/build_site.py`).
- Releases are cut automatically when the package version changes: the workflow tags, tests, publishes the
  container image to GHCR and creates the GitHub Release.

### Changed
- CI runs on every branch, and verifies that committed benchmark results reproduce exactly.

## [0.3.0] - 2026-11-17

### Added
- **OpenRouter provider** for any `vendor/model` id (`secondlook/llm.py`): strict JSON-schema output where
  the provider supports it; billed cost and the serving provider recorded per call.
- **Provider chain** `OPENROUTER_PROVIDERS="relace/fp4,wafer/us,morph/fp8"`: providers are tried strictly in
  order with OpenRouter's own fallbacks disabled. Providers without `response_format` support (e.g. Relace)
  are called in prompt-JSON mode and their reply is validated against the schema; errors, rate limits and
  invalid JSON move to the next provider.
- **Rate limiting** for OpenRouter: process-wide sliding window (`OPENROUTER_RPM`, default 20/min) shared by
  all threads and models, optional hard cap `OPENROUTER_MAX_REQUESTS`, `Retry-After` honoured.
- `secondlook llm-smoke <models…>`: JSON round-trip + stage-1 review of the demo bug, reports the provider.
- Benchmark runs with free models: ERNIE 5.5 Flash and Nemotron 3.5 Super on a 30-PR stratified sample,
  and a paired model ablation; GLM-5.3-Flash timing run.
- `SANDBOX_SETUP_TIMEOUT` to bound dependency installation.
- Release tooling: `CHANGELOG.md`, `make release`, tag-triggered release workflow, contributor docs,
  `/version` endpoint, project website (`site/`).

### Fixed
- Reasoning models could spend the whole output budget thinking and return `{"candidates": []}`;
  reasoning now has its own cap so the JSON answer always fits.

## [0.2.0] - 2026-11-16

### Added
- **Oracle** (`bench/oracle.py`, `make oracle`): runs each mined fix's own regression test in the sandbox on
  the buggy and the fixed tree. 101/214 bug PRs (47%) are observable by execution (Go 62%, JS 37%, Python 42%).
- Diluted benchmark (275 PRs): each bug mixed with an unrelated real change, after the plain set proved
  trivially localisable (a largest-hunk baseline reached 99.5% recall).
- Monthly spend cap per installation; org-wide `.secondlook.yml` fallback in `<owner>/.github`;
  `secondlook export-feedback`.

### Changed
- Queue leases are tokens: a reclaimed job's previous holder can no longer complete, fail or heartbeat it.
  The heartbeat covers the whole job; shutdown releases jobs without consuming an attempt.
- Git auth uses an HTTP header via environment config; tokens never appear in URLs, argv or `.git/config`.
- PR diffs are computed locally (no size limit); review posting falls back to per-comment on HTTP 422.

### Fixed
- 13 issues from an independent code review, including symlink reads that could leak host files into
  prompts, diff parsing with form feeds / U+2028 / non-ASCII paths, check runs left `in_progress`,
  comment history deleted on re-post, fingerprint collisions on identical lines, unbilled failed LLM calls.
- Sandbox: a dead Docker daemon was reported as a failing test (could "confirm" untested bugs); npm/DNS,
  Node loader and silent exits were misclassified as test failures; pip silently skipped unknown extras;
  PEP 735 dependency groups were not installed; env-cache writes raced between threads; old Go code failed
  on vet; Go toolchains are now served offline from the setup cache.

## [0.1.0] - 2026-11-16

### Added
- GitHub App service: HMAC-verified webhooks with delivery-ID dedup, durable Postgres queue
  (`SKIP LOCKED`, leases, retries, dead letter, supersession), per-installation token bucket shared across
  processes, stale-SHA cancellation, comment create/edit/resolve by content fingerprint, check runs.
- Review pipeline: context builder (touched functions, callers, related tests, conventions, custom rules),
  stage 1 candidates, stage 2 sandbox verification (generated test on HEAD and BASE + judge), stage 3
  filtering with suggestion blocks.
- Sandbox: Docker `--network none` with dependency env cache; `unshare` fallback.
- `.secondlook.yml` per repository; feedback loop (reactions sweep, changed-line detection).
- Dashboard (`/`, `/reviews/{id}`, `/api/stats`, `/metrics`).
- Benchmark mined from 27 repositories (324 PRs, Python / JS-TS / Go), scorer with bootstrap CIs, hand
  labelling, ablation runner, replay cache; deploy config for Fly.io, docker-compose, CI.

[Unreleased]: https://github.com/kaushik-3009/SecondLook/compare/v0.7.0...HEAD
[0.7.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/kaushik-3009/SecondLook/releases/tag/v0.1.0
