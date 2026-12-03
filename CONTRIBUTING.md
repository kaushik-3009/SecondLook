# Contributing

## Setup

```bash
pip install -e '.[dev]'
make test          # needs Postgres: TEST_DATABASE_URL (default postgresql://postgres@127.0.0.1:5432/secondlook_test)
make bench         # rescoring from committed data must reproduce bench/results/ exactly
```

`SL_DOCKER_TESTS=1 make test` also runs the sandbox tests against Docker.

## Use it on a repository

As a GitHub Action, with no server:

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

The Action uses GLM-5.3-Flash through OpenRouter unless you set `model`; you pay OpenRouter directly.

As a GitHub App on your own server: `./deploy/fly-deploy.sh my-second-look` (or `make deploy-fly APP=...`) creates
the Fly app, a Postgres database, sandbox storage and secrets, deploys a web machine and a worker, and prints a
setup link. Open it, click **Create GitHub App**, then **Install on repositories**. On any other Docker host,
`docker compose up -d` and the same `/setup` link. Details: [setup guide](https://second-look-gamma.vercel.app/docs#install).

## Run a review locally

No GitHub needed: review a branch of any local repository.

```bash
pip install -e .
export OPENROUTER_API_KEY=sk-or-...
export OPENROUTER_PROVIDERS=wafer/us,tenstorrent/fp8,darkbloom/fp4
python -m secondlook.cli review-local ./my-repo --base main --head my-branch --model z-ai/glm-5.3-flash
```

A minimal `.secondlook.yml` (every option: [configuration](https://second-look-gamma.vercel.app/docs#config)):

```yaml
severity_threshold: medium
min_tier: confirmed        # only post execution-proven bugs
max_comments: 3
ignore_paths: ["migrations/**"]
```

`make help` lists every target.

## Branches and commits

- `main` is always releasable. Work on short-lived branches (`feat/…`, `fix/…`, `bench/…`) and merge by PR.
- Commit subjects are imperative and say what changed ("Cap reasoning tokens so the JSON answer fits").
  The body says why, and names any metric that moved.
- Every user-visible change adds a line under `## [Unreleased]` in `CHANGELOG.md`
  (Added / Changed / Fixed / Removed).

## What a change needs

| Change | Also required |
|---|---|
| Pipeline, prompts, filtering | A benchmark run on at least the 30-PR sample, with the numbers in the PR description. Never report a precision gain without a paired run (`bench.score` prints paired deltas) |
| Sandbox / verification classifier | A test in `tests/test_units.py` or `tests/test_review_fixes.py` with the exact tool output that motivated it |
| Database | A new `secondlook/migrations/NNN_*.sql`; additive only (no drops in the same release that stops using a column) |
| GitHub API usage | Goes through `secondlook/github/client.py` (rate limiting, retries) |
| Secrets | Never logged, written to disk, put in URLs or committed |

## Versioning and releases

Semantic versioning. During `0.x`, minor versions may change configuration or the schema; migrations always
run automatically on boot.

```bash
make release VERSION=0.6.0      # tests, bump secondlook/__init__.py, date CHANGELOG, commit, annotated tag
git push origin main --follow-tags
```

A version change on `main` (or a pushed `v*` tag) runs `.github/workflows/release.yml`. It checks the tag matches
`secondlook.__version__`, runs the tests, builds and pushes `ghcr.io/kaushik-3009/secondlook:<version>` and
`:latest`, creates a GitHub Release whose notes are that version's CHANGELOG section, and moves the `v0` tag
that the GitHub Action reference `kaushik-3009/SecondLook@v0` points to. A deployment can be checked with `GET /version`.

Hotfix: branch from the release tag, fix, `make release VERSION=x.y.(z+1)`, merge back to `main`.
