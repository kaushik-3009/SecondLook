# Changelog

All notable changes to Second Look. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/)
and the project uses [Semantic Versioning](https://semver.org/): while on `0.x`, a minor bump may change
configuration or the database schema (migrations are always additive and run automatically).

## [Unreleased]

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

[Unreleased]: https://github.com/kaushik-3009/SecondLook/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/kaushik-3009/SecondLook/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/kaushik-3009/SecondLook/releases/tag/v0.1.0
