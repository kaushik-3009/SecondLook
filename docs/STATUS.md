# Status and hand-off checklist

Last updated: 2026-11-16.

## Done and verified here

| Area | State | Evidence |
|---|---|---|
| Webhook ingestion (HMAC, delivery dedup, fast 202, durable enqueue) | ✅ | `tests/test_service.py` (HTTP endpoint, duplicates, supersession, close, command, install) |
| Postgres queue (SKIP LOCKED, leases, heartbeat, retries, dead letter, dedup, group cancel) | ✅ | `tests/test_service.py` |
| Per-installation token bucket shared across processes + GitHub header handling | ✅ | `tests/test_units.py`, `tests/test_service.py` |
| Stale-SHA handling (before checkout, at every stage, before posting) | ✅ | `tests/test_worker_e2e.py::test_stale_sha_is_not_reviewed`, `::test_superseded_running_job_stops` |
| Comment lifecycle (create, no duplicates on re-review, resolve when author fixes, 422 fallback) | ✅ | `tests/test_worker_e2e.py::test_review_lifecycle`, `::test_poster_falls_back…` |
| `.secondlook.yml` (base-branch, org-wide fallback in `<owner>/.github`) | ✅ | `tests/test_units.py` |
| Pipeline: candidates → sandbox verification (HEAD + BASE differential) → filter | ✅ with a scripted model | `tests/test_pipeline_e2e.py`: real bug **confirmed** by a failing test that passes on base; false claim **refuted** because its test passes; style nit dropped |
| Sandbox: Docker `--network none`, unshare backend, path-escape guard, env cache | ✅ | `tests/test_pipeline_e2e.py` (+ `SL_DOCKER_TESTS=1` runs the Docker variant) |
| Anthropic client usage (structured output, effort, fallbacks, prompt caching, cost, replay cache) | ✅ against a mocked client | `tests/test_llm.py` |
| Dashboard + `/api/stats` + `/metrics` + review drill-down | ✅ | rendered with rows produced by the e2e worker test |
| Feedback loop (reactions sweep, lines changed, export) | ✅ | `tests/test_worker_e2e.py`, `secondlook export-feedback` |
| Benchmark: 324 plain + 275 diluted PRs, 27 repos, 3 language groups | ✅ | `bench/data/`, `bench/README_MINING.md` |
| Scorer, labeller, ablation runner, replay cache, oracle | ✅ | `make bench` reproduces `bench/results/` |
| Deploy config (Dockerfile, Fly process groups + volume, inner dockerd, compose, App manifest, CI) | ✅ written; ⏳ not deployed | `Dockerfile`, `fly.toml`, `deploy/`, `.github/workflows/ci.yml` |

## Needs you (credentials / accounts / time)

1. **Anthropic API key → benchmark numbers.** `export ANTHROPIC_API_KEY=… && make bench-all SAMPLE=120`
   (≈ $100–200 at Opus 5.5 list prices for all four LLM runs on 120 PRs; the full 275 is ≈ 2.3× that). Then
   `python -m bench.label --run full --n 40` (~30 min of labelling) and `make bench`. Commit `bench/runs`,
   `bench/cache`, `bench/results`, `bench/labels`. After that, `make bench` reproduces everything
   offline and `make bench-replay` re-executes from the cache.
2. **Oracle: done.** 101/214 bug PRs (47%) are confirmed by their upstream regression test in the
   sandbox (Go 62%, JS 37%, Python 42%); see `docs/EVALUATION.md` §5. Re-run with `make oracle`
   (normal network) or `make oracle-proxy` (behind an egress proxy on localhost; dev only).
3. **GitHub App + deploy.** Follow `docs/DEPLOY.md` (create the App, `fly launch`, secrets, volume,
   `fly deploy`). Then install it on a couple of your own repos.
4. **Acceptance demo.** Push `docs/demo/project` to a public repo and open a PR with `docs/demo/bug.patch`
   (exact commands in `docs/DEPLOY.md`). Expected: one inline comment, tier *confirmed*, with a suggestion.
5. **Dogfooding (2 weeks).** Keep it installed on your active repos; react 👍/👎 on its comments. Then
   `secondlook export-feedback --out live.jsonl` and add the accept / lines-changed rates next to the
   benchmark numbers in `docs/EVALUATION.md` §6.

An independent code review of the service found 13 issues (lease ownership, symlink reads, diff parsing
with form feeds / non-ASCII paths, check runs left open, shutdown handling, config validation, fingerprint
collisions, unbilled failed LLM calls, and more). All are fixed, with regression tests in
`tests/test_review_fixes.py` and `tests/test_worker_e2e.py`.

## Known gaps / next steps

- Only the TypeScript repos in the JS group have type-checking in the sandbox via the repo's own tooling;
  there is no generic `tsc` step.
- The `unshare` sandbox backend is network-isolated but shares the worker's filesystem view; prefer Docker.
- Context extraction for JS/TS/Go is regex + brace matching (no tree-sitter), which is good enough for
  function bodies but can miss arrow functions assigned in object literals.
- Spend control is a single monthly cap per installation (`INSTALLATION_MONTHLY_BUDGET_USD`); reviews past
  the cap are recorded as `skipped / budget_exceeded`. It counts every LLM call, including reviews that
  were later cancelled. It is a soft cap: reviews already running when it is crossed finish. There is no per-repo cap.
