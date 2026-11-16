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
2. **Oracle with network.** `make oracle` validates every benchmark bug against its upstream regression
   test in the sandbox. In this build environment the setup containers had no internet egress, so only
   repos whose dependencies were already satisfied could run (see `bench/results/oracle.json`). On a
   normal machine with Docker, run `make oracle` as is. Behind an egress proxy, set
   `SANDBOX_FORWARD_PROXY=1` and `SANDBOX_CA_BUNDLE=/path/ca.pem`; if the proxy is on localhost, also
   set `SANDBOX_SETUP_NETWORK=host`, but only on a dev machine, since it gives the dependency-install step
   host networking.
3. **GitHub App + deploy.** Follow `docs/DEPLOY.md` (create the App, `fly launch`, secrets, volume,
   `fly deploy`). Then install it on a couple of your own repos.
4. **Acceptance demo.** Push `docs/demo/project` to a public repo and open a PR with `docs/demo/bug.patch`
   (exact commands in `docs/DEPLOY.md`). Expected: one inline comment, tier *confirmed*, with a suggestion.
5. **Dogfooding (2 weeks).** Keep it installed on your active repos; react 👍/👎 on its comments. Then
   `secondlook export-feedback --out live.jsonl` and add the accept / lines-changed rates next to the
   benchmark numbers in `docs/EVALUATION.md` §6.

## Known gaps / next steps

- Only the TypeScript repos in the JS group have type-checking in the sandbox via the repo's own tooling;
  there is no generic `tsc` step.
- The `unshare` sandbox backend is network-isolated but shares the worker's filesystem view; prefer Docker.
- Context extraction for JS/TS/Go is regex + brace matching (no tree-sitter), which is good enough for
  function bodies but can miss arrow functions assigned in object literals.
- Spend control is a single monthly cap per installation (`INSTALLATION_MONTHLY_BUDGET_USD`); reviews past
  the cap are recorded as `skipped / budget_exceeded`. There is no per-repo cap.
