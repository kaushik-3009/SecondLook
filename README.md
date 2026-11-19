<div align="center">

<img src="web/favicon.svg" width="56" alt="">

# Second Look

**Code review that proves the bug before it comments.**

Second Look reviews every pull request, writes a test for each bug it suspects and runs it in an isolated sandbox,
against your change and against `main`. Suspicions whose test passes are dropped; bugs it proves come with the
failing output and a one-click fix. Set `min_tier: confirmed` and it posts nothing it hasn't proven.

[Website](https://second-look-gamma.vercel.app) · [Docs](https://second-look-gamma.vercel.app/docs) · [Benchmarks](https://second-look-gamma.vercel.app/benchmarks) · [Changelog](CHANGELOG.md)

![version](https://img.shields.io/badge/version-0.6.0-2742c9) ![python](https://img.shields.io/badge/python-3.11%2B-2742c9) ![languages](https://img.shields.io/badge/reviews-Python%20·%20JS%2FTS%20·%20Go%20·%20Java-5b6577)

</div>

<p align="center"><img src="docs/assets/review-comment.png" width="640" alt="A Second Look review comment: the bug, a failing test on the pull request, a passing run on main, and a suggested fix"></p>

## Why

AI review comments are mostly guesses, so teams learn to skip them. Second Look treats each suspicion as a hypothesis
and tries to break it by running code before anyone sees it:

1. **Suspect.** First, evidence that needs no model: your own tests near the change, run on both branches, and files
   the change leaves unparseable or names it uses without defining. Then the model reads each changed function before
   and after, its callers, related tests and your conventions. A suspicion only counts if it names exact inputs, the
   wrong result and the right one.
2. **Prove.** Writes a focused test asserting the correct behaviour and runs it offline in a locked-down container,
   on your branch and on `main`. A passing test only refutes a suspicion if it actually executed the suspected lines,
   and a strict second check rejects tests with the wrong expectation.
3. **Speak.** Drops refuted suspicions, style nits and duplicates; ranks the rest, caps them per pull request and posts
   them inline with the test and its output. Suggested fixes are applied and the test rerun first: a fix marked
   "checked" makes the failing test pass.

<p align="center"><img src="docs/assets/architecture.svg" width="820" alt="Architecture: GitHub webhooks go to the web service, which queues work in Postgres; workers suspect, prove in a sandbox and speak back to GitHub"></p>

## Results

Measured on bugs that real open-source projects shipped and later fixed, each mixed with unrelated real changes,
plus clean pull requests to count false alarms. Full methodology on the [benchmarks page](https://second-look-gamma.vercel.app/benchmarks).

<!-- bench:start -->
Version 0.6.0 on 39 real pull requests, next to the previous version and a simple baseline on the same pull requests:

| Reviewer | Comments that point at the real bug | Comments per clean pull request | Bugs found |
|---|---:|---:|---:|
| **Second Look 0.6.0** | 70% | 0.13 | 54% |
| Second Look 0.5.0 (previous version) | 60% | 0.27 | 54% |
| Simple baseline: always comments on the biggest change | 23% | 1.00 | 38% |

When a failing test proved the bug, Second Look was right **85%** of the time (11 of 13). A comment counts as right only if it lands within three lines of the fix the project shipped. Model cost: $0.0023 per pull request.

The previous version, 0.5.0, was also measured on all 275 pull requests in the benchmark: 59% of comments pointed at the real bug, 0.31 comments per clean pull request, 53% of bugs found.
<!-- bench:end -->

## Features

| | |
|---|---|
| **Proof attached** | Confirmed comments include the generated test, its failing output and the passing run on `main`. |
| **Quiet by default** | Comments update in place on new pushes and resolve themselves when you fix the flagged lines. |
| **Force-push aware** | A new push cancels the review of the old commit mid-flight; nothing is posted about code that's gone. |
| **Per-repo policy** | `.secondlook.yml`: severity and confidence thresholds, ignored paths, conventions, custom rules, sandbox setup. Org-wide defaults from your `.github` repository. |
| **Any model** | GLM-5.3-Flash through OpenRouter by default (about a quarter of a cent per review). Any other OpenRouter model, with an ordered provider list and automatic fallback, or Claude through the Anthropic API. |
| **Tests that need services** | Postgres, Redis or any container next to your tests, with no internet. `secondlook suggest-config` drafts the setup from your `docker-compose.yml`. |
| **Keeps the proof** | With the GitHub App, reply `@second-look add test` to a confirmed comment and the test that proved the bug is committed to your branch. |
| **Spend control** | Hard budget per process and a monthly budget per installation. |
| **Production-grade** | Verified, deduplicated webhooks; a durable queue with leases and retries; GitHub rate limits per installation; a dashboard with accept rates, latency and cost per review. |
| **Sandboxed** | Tests run with no network, no capabilities and strict limits. Tokens never enter the checkout; symlinks in pull requests are never followed. |

<p align="center"><img src="docs/assets/dashboard.png" width="560" alt="The Second Look dashboard"></p>

## Quick start

### As a GitHub Action (no server)

```yaml
# .github/workflows/second-look.yml
on: pull_request
permissions: { contents: read, pull-requests: write }
jobs:
  review:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: kaushik-3009/SecondLook@v0
        with:
          openrouter-api-key: ${{ secrets.OPENROUTER_API_KEY }}
          min-tier: confirmed        # only post execution-proven bugs
          fail-on: none              # or "confirmed" to block the merge
```

Re-runs edit their earlier comments instead of duplicating them, and threads resolve when the flagged lines change.
The Action uses GLM-5.3-Flash through OpenRouter unless you set `model`; you pay OpenRouter directly.

### Locally

```bash
pip install -e .

# Try it on a local branch, no GitHub needed
export OPENROUTER_API_KEY=sk-or-...
export OPENROUTER_PROVIDERS=wafer/us,tenstorrent/fp8,darkbloom/fp4
python -m secondlook.cli review-local ./my-repo --base main --head my-branch --model z-ai/glm-5.3-flash
```

### As a GitHub App on your own server (Fly.io, one command)

```bash
./deploy/fly-deploy.sh my-second-look      # or: make deploy-fly APP=my-second-look
```

It creates the Fly app, a Postgres database, sandbox storage and secrets, deploys a web machine and a worker,
and prints a setup link. Open it, click **Create GitHub App**, then **Install on repositories**: the App is
created with the right permissions and its credentials go straight into your database. Any other Docker host:
`docker compose up -d`, then the same `/setup` link. Details in [the deployment guide](docs/DEPLOY.md).

```yaml
# .secondlook.yml
severity_threshold: medium
min_tier: confirmed        # only post execution-proven bugs
max_comments: 3
ignore_paths: ["migrations/**"]
```

## Documentation

| | |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Processes, queue, pipeline, data model and failure modes |
| [Configuration](docs/CONFIG.md) | Every `.secondlook.yml` option |
| [Deployment](docs/DEPLOY.md) | GitHub App setup, Fly.io, Docker Compose |
| [Operations](docs/OPERATIONS.md) | Runbook: queue, rate limits, costs, rollbacks |
| [Evaluation](docs/EVALUATION.md) | How the benchmark is built and scored |
| [Security](SECURITY.md) | Threat model and reporting |

## Development

```bash
pip install -e '.[dev]'
make test        # needs Postgres (TEST_DATABASE_URL)
make bench       # recompute every benchmark result from committed data, offline
make help        # all targets
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for branching, the release process and what each kind of change needs.
