# Second Look

![version](https://img.shields.io/badge/version-0.3.0-2742c9) ![tests](https://img.shields.io/badge/tests-60%20passing-1f7a43) ![bench](https://img.shields.io/badge/benchmark-599%20PRs%20%C2%B7%203%20languages-5b6577)

A GitHub App that reviews pull requests, **runs code in a sandbox to confirm suspected bugs**, and posts
only high-confidence inline comments, usually with a one-click suggested fix. It is built to be operated
like a production service, and its precision is *measured* on a benchmark mined from real bug fixes.

```
 GitHub ──webhook──▶ web (FastAPI) ──verify HMAC, dedupe delivery, INSERT job──▶ Postgres queue
                         │ 202 in ~ms                                              │ FOR UPDATE SKIP LOCKED
                         ▼                                                         ▼
                    dashboard /api/stats                             worker(s): checkout PR @ exact SHA
                                                                       ├─ context: diff, touched functions,
                                                                       │  callers, related tests, .secondlook.yml
                                                                       ├─ Stage 1  LLM proposes candidate bugs
                                                                       ├─ Stage 2  LLM writes a failing test →
                                                                       │           run offline in Docker on HEAD
                                                                       │           and BASE → judge → tier
                                                                       ├─ Stage 3  drop nits/dupes/low-tier, rank, cap N
                                                                       └─ post review: create / edit / resolve
                                                                          comments by fingerprint (no duplicates)
```

## What a comment looks like

> 🐛 **`last_n` returns n-1 items** · _high_ · `off-by-one`
>
> `start` is computed as `len(items) - n + 1`, so the slice drops one element.
>
> **Failing scenario:** `last_n([1, 2, 3], 2)` returns `[3]` instead of `[2, 3]`.
>
> ✅ **Confirmed by execution**: a targeted test fails on this PR's code.
> <details><summary>Test and output</summary>… the generated test, the failing output, and "the same test passes on the base branch" …</details>
>
> ```suggestion
>     start = len(items) - n
> ```

## Highlights

| Area | What's there |
|---|---|
| Ingestion | HMAC-SHA256 signature check, `X-GitHub-Delivery` dedup (primary key), enqueue in the same transaction, `202` immediately (`secondlook/webhooks.py`) |
| Queue | Durable Postgres queue: `SKIP LOCKED` claims, leases + heartbeats (crashed workers' jobs are reclaimed), exponential backoff, dead-letter, `dedup_key`, `group_key` supersession (`secondlook/queue.py`) |
| Stale SHAs | A new push cancels queued *and running* reviews of the PR (cooperative checkpoints); the worker re-checks the head SHA before checkout and again right before posting (`worker.py`) |
| Rate limits | Token bucket per installation **shared across processes in Postgres**; mutating calls cost more; honours `x-ratelimit-*` / `retry-after`; blocks the bucket until reset (`github/ratelimit.py`, `github/client.py`) |
| No duplicates | Content-based fingerprints; re-reviews PATCH the existing comment, re-post + resolve when the code moved, resolve the thread when the author changed the flagged lines (`poster.py`) |
| Multi-tenant | `.secondlook.yml` read from the **base** branch (a PR can't change its own policy): severity threshold, minimum tier, max comments, ignored paths, custom rules, conventions, sandbox setup/test command |
| Verification | LLM writes a test asserting correct behaviour → offline Docker run (`--network none`, caps dropped, mem/cpu/pid limits) on HEAD; infra failures get repair rounds; failing tests are re-run on BASE (differential); a strict judge decides; untestable claims get a skeptic pass (`pipeline/verify.py`, `sandbox.py`) |
| Feedback | 👍/👎 reactions swept hourly; "author changed the flagged lines" detected on re-review and on PR close; accept/dismiss rates on the dashboard |
| Dashboard | Reviews, findings, tier mix, drop reasons, accept/dismiss rate, lines-changed rate, latency p50/p95, cost per PR, LLM cost by stage, per-review drill-down (`/`, `/reviews/{id}`, `/api/stats`, `/metrics`) |
| Evaluation | 324 + 275 synthetic PRs mined from 27 repos (Python, JS/TS, Go), scorer with bootstrap CIs, hand-labelling tool, ablations, oracle check of the sandbox (`bench/`) |

## Quick start (local)

```bash
pip install -e '.[dev]'
cp .env.example .env            # GitHub App + ANTHROPIC_API_KEY
make test                       # needs a local Postgres (TEST_DATABASE_URL)
make dev                        # or: docker compose up --build  (Postgres + web + worker)
```

Dry-run the reviewer on any local repo, no GitHub needed:

```bash
python -m secondlook.cli review-local /path/to/repo --base main --head my-branch
```

## Benchmark

```bash
make bench          # reproduce every committed result from committed data: no network, no API key
make oracle         # run the upstream fixes' own regression tests in the sandbox (no API key)
make bench-all SAMPLE=120   # main run + ablations against the API, then score
```

The method, metric definitions, the known weaknesses of the benchmark, and the current numbers are in
[`docs/EVALUATION.md`](docs/EVALUATION.md); the generated table is in [`bench/results/REPORT.md`](bench/results/REPORT.md).

## Docs

- [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md): components, data model, failure modes
- [`docs/EVALUATION.md`](docs/EVALUATION.md): benchmark construction, metrics, ablations, results
- [`docs/DEPLOY.md`](docs/DEPLOY.md): creating the GitHub App, deploying to Fly.io, installing on repos
- [`docs/OPERATIONS.md`](docs/OPERATIONS.md): runbook (stuck queue, rate limits, costs, rollbacks)
- [`docs/CONFIG.md`](docs/CONFIG.md): `.secondlook.yml` reference
- [`docs/STATUS.md`](docs/STATUS.md): what is done, what still needs credentials or time
- [`CHANGELOG.md`](CHANGELOG.md) · [`CONTRIBUTING.md`](CONTRIBUTING.md) (branching, releases) · [`SECURITY.md`](SECURITY.md)
- [`site/index.html`](site/index.html): the project website (single static page; serve it from anywhere)
