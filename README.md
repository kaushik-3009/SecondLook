<div align="center">

<img src="web/favicon.svg" width="56" alt="Second Look logo">

# Second Look

**Code review that tries to prove each bug before it comments.**

A GitHub reviewer for Python, JavaScript/TypeScript, Go and Java. For each bug it suspects, it writes a test and runs
it in a sandbox on your branch and on `main`, and comments with the failing output and a suggested fix checked against that test.

[Website](https://second-look-gamma.vercel.app) · [Docs](https://second-look-gamma.vercel.app/docs) · [Benchmarks](https://second-look-gamma.vercel.app/benchmarks) · [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md)

![version](https://img.shields.io/badge/version-0.7.0-2742c9) ![license](https://img.shields.io/badge/license-MIT-2742c9) ![python](https://img.shields.io/badge/python-3.11%2B-2742c9) ![languages](https://img.shields.io/badge/reviews-Python%20·%20JS%2FTS%20·%20Go%20·%20Java-5b6577)

</div>

<p align="center"><img src="docs/assets/how-it-works.svg" width="820" alt="One review, animated: three suspicions; the first is proven by a test that fails on the pull request and passes on main, the other two are dropped; the proven bug is posted with its test output and a checked fix"></p>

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

When a failing test proved the bug, Second Look was right **85%** of the time (11 of 13). A comment counts as right only if it lands within three lines of the fix the project shipped. Reviews used GLM-5.3-Flash; model cost was $0.0023 per pull request.

The previous version, 0.5.0, was also measured on all 275 pull requests in the benchmark: 59% of comments pointed at the real bug, 0.31 comments per clean pull request, 53% of bugs found.
<!-- bench:end -->

On 13 commits from two real Python services, replayed as pull requests and checked by hand, 4 of its 6 comments
were real bugs, and the authors later fixed 3 of them on their own. With Redis and Postgres added to the sandbox, it
also proved a race that refunds the same tickets twice, still present in that code.

## How it works

Each suspicion is treated as a hypothesis, and Second Look tries to break it by running code before anyone sees it:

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

A posted comment, as it appears on the pull request:

<p align="center"><img src="docs/assets/review-comment.png" width="680" alt="A Second Look review comment on a pull request: an off-by-one bug confirmed by a failing test, with a suggested fix marked as checked"></p>

GitHub sends webhooks to the web service, which queues the review in Postgres; a worker runs the three stages and
posts back to GitHub.

<p align="center"><img src="docs/assets/architecture.svg" width="820" alt="Architecture: GitHub webhooks go to the web service, which queues work in Postgres; workers suspect, prove in a sandbox and speak back to GitHub"></p>

## Features

| | |
|---|---|
| **Proof attached** | Confirmed comments include the generated test, its failing output and the passing run on `main`. |
| **Comments stay current** | Comments update in place on new pushes and resolve themselves when you fix the flagged lines. |
| **Force-push aware** | A new push cancels the review of the old commit mid-flight; nothing is posted about code that's gone. |
| **Per-repo policy** | `.secondlook.yml`: severity and confidence thresholds, ignored paths, conventions, custom rules, sandbox setup. Org-wide defaults from your `.github` repository. |
| **Any model** | GLM-5.3-Flash through OpenRouter by default, any other OpenRouter model with an ordered provider list and automatic fallback, or Claude through the Anthropic API. You pay the provider directly. |
| **Tests that need services** | Postgres, Redis or any container next to your tests, with no internet. `secondlook suggest-config` drafts the setup from your `docker-compose.yml`. |
| **Keeps the proof** | With the GitHub App, reply `@second-look add test` to a confirmed comment and the test that proved the bug is committed to your branch. |
| **Spend control** | Hard budget per process and a monthly budget per installation. |
| **Service** | Verified, deduplicated webhooks; a durable queue with leases and retries; GitHub rate limits per installation; a dashboard with accept rates, latency and cost per review. |
| **Sandboxed** | Tests run with no network, no capabilities and strict limits. Tokens never enter the checkout; symlinks in pull requests are never followed. |

<p align="center"><img src="docs/assets/dashboard.png" width="560" alt="The Second Look dashboard"></p>

## Quick start

- **GitHub Action**, no server: add one workflow file ([setup](https://second-look-gamma.vercel.app/docs#action)).
- **Your own server**: `./deploy/fly-deploy.sh my-second-look` deploys to Fly.io and prints a link that creates the
  GitHub App in one click ([setup guide](https://second-look-gamma.vercel.app/docs#install)).

## Documentation

| | |
|---|---|
| [Install](https://second-look-gamma.vercel.app/docs#install) | GitHub Action, one-command Fly.io deploy, any Docker host |
| [Configuration](https://second-look-gamma.vercel.app/docs#config) | Every `.secondlook.yml` option |
| [Benchmarks](https://second-look-gamma.vercel.app/benchmarks) | How the benchmark is built, and the results |
| [Changelog](CHANGELOG.md) | What changed in each version |
| [Security](SECURITY.md) | Threat model and reporting |

## Contributing

Running it locally, development and benchmarks: see [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
