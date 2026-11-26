# Architecture

![Architecture](assets/architecture.svg)

## Processes

| Process | Code | Scales | Notes |
|---|---|---|---|
| `web` | `secondlook/app.py` | horizontally, stateless | Webhook endpoint, dashboard, `/api/stats`, `/metrics`, `/healthz`, `/readyz`. Runs migrations on boot (advisory-locked). |
| `worker` | `secondlook/worker.py` | horizontally; `WORKER_CONCURRENCY` threads each | Claims jobs, runs reviews and feedback sweeps, hosts the sandbox (inner `dockerd` on Fly). One worker thread runs the hourly scheduler tick (enqueues are deduplicated, so several workers can tick safely). |
| Postgres | `secondlook/migrations/` | managed | Single source of truth: deliveries, queue, reviews, findings, comments, feedback, LLM calls, rate buckets. |

## Request path

1. **Webhook** `POST /webhooks/github`: verify `X-Hub-Signature-256` (constant-time HMAC), then, in one
   transaction: insert the delivery id (`ON CONFLICT DO NOTHING`: a redelivery is a no-op), route the event,
   insert the `reviews` row and the job, and record the outcome. Respond `202`. No GitHub API calls and no
   git happen on this path, so we stay far inside GitHub's 10-second delivery timeout.
2. **Supersession**: every PR has a queue `group_key` (`review:owner/repo#N`). A `synchronize` (push or
   force-push) cancels queued and running jobs in the group and marks their reviews `cancelled`
   with `superseded_by`. Already-reviewed SHAs are not reviewed again unless a maintainer asks
   (`@second-look review`).
3. **Worker** claims with `FOR UPDATE SKIP LOCKED`, holds a lease (`locked_until`) renewed by a heartbeat
   thread. If a worker dies, its lease expires and the job is reclaimed (attempt counter increments; after
   `max_attempts` it's dead-lettered as `failed`).
4. **Review job**:
   - fetch the PR; if its head SHA differs from the job's, stop (`stale_sha`). The newer push has its own job.
   - read `.secondlook.yml` from the **base** SHA.
   - fetch into a per-repo bare mirror *by URL with a short-lived installation token* (the token is never
     written to `.git/config`, because the sandbox can read the checkout), then make worktrees for HEAD and
     the merge base.
   - run the pipeline with a `check_cancelled` callback polled at every stage boundary and before every
     LLM call / sandbox run.
   - re-check the head SHA right before posting.
   - persist findings + LLM calls; post/edit/resolve comments; update the check run; record latency
     (webhook receipt → posted) and cost.
5. **Feedback**: GitHub sends no webhook for reactions, so an hourly `feedback` job sweeps reactions on our
   comments (excluding our own bot). Changed lines are detected two ways: on every re-review (resolve the
   thread if the author modified the flagged lines) and on PR close (final sweep).

## Review pipeline (`secondlook/pipeline/`)

| Stage | Input | Output | Precision lever |
|---|---|---|---|
| Context (`context.py`) | checkout + diff + config | annotated diff with new-file line numbers, full bodies of touched functions (Python via `ast`, Go/JS/TS via brace matching), call sites (`git grep -w`), related tests, test framework, conventions, custom rules | Reduces "this looks wrong in isolation" false positives |
| 1 Candidates (`candidates.py`) | context | ≤ 8 candidates: path, line, severity, category, explanation, concrete failing scenario, calibrated confidence, optional fix | Prompt forbids nits; each claim must carry an executable scenario |
| 2 Verification (`verify.py`) | candidate | tier: `confirmed` / `plausible` / `unverified` / `refuted` | Execution: a test that **passes** on HEAD refutes the claim; a test that fails on HEAD *and* BASE marks a broken expectation or pre-existing bug; a strict judge rejects wrong expectations |
| Static checks (`static_checks.py`) | every changed file | `confirmed` candidates, no model | A changed Python file that no longer parses (and did on the base branch) is reported with the parser error. A model-written test can only see this as an import error, which counts as inconclusive |
| 3 Filter (`filter.py`) | candidates | ≤ `max_comments` | Style regex, ignored paths, outside-diff, tier/severity thresholds, near-duplicate merging, score = severity × tier × confidence |

Verification details:
- The test-writing call gets the candidate, the line-numbered file, the diff, the test framework and an
  existing related test as a style example. It must assert *correct* behaviour.
- Runs are classified per language as `pass` / `fail` / `infra` (import errors, compile errors, no tests
  collected, `[setup failed]`, timeouts…). `infra` triggers up to two repair rounds with the output fed back;
  a missing package gets the project's declared dependencies in the feedback.
- **Coverage gate** (`coverage.py`). Every run records which lines of the suspected file executed: a line
  tracer loaded through `sitecustomize` for Python, `-coverprofile` for Go, `NODE_V8_COVERAGE` for plain
  Node runners, istanbul through jest/vitest (TypeScript via source maps), JaCoCo for Maven. A test that
  passes *without executing the flagged lines* refutes nothing: the retry is told
  so, and if no test reaches the code the outcome is `inconclusive` rather than `refuted`. Unsupported runners
  (Gradle, ts-node/tsx, vitest without a coverage provider, Maven projects that set their own `argLine`)
  report "unknown" and keep the old rule.
- **Fix check.** For a confirmed bug with a suggested fix, the fix is applied to a copy and the proving test
  rerun. Passing fixes are labelled as checked; failing ones are not offered.
- **Options.** `double_check_refutations` asks for a second, differently-angled test before a suspicion is
  dropped; `explore` runs a model-written probe script first so the test starts from observed behaviour.

Evidence that needs no model runs around the model stages:

| Check | When | Posts |
|---|---|---|
| Parse check (`static_checks.py`) | before stage 1 | a changed Python/Go/JS file that no longer parses (its base did) |
| Undefined names (pyflakes) | before stage 1 | a name the change uses but never defines or imports, on a changed line |
| Existing tests (`existing_tests.py`) | before verification | a related existing test (Python, JS/TS via jest, vitest or mocha) or package test (Go) that passes on base and fails on head |
| Type checks (`type_checks.py`) | before verification | a `tsc`, `go vet` or `mypy` error on a changed line that the base didn't have |

Feedback (`learning.py`): unproven comments in a category a repository's team keeps dismissing (👎 or
deleted at least 3 times, 3x more than 👍 or fixed, last 180 days) are held back and listed in the summary.
- Dependency installation (`prepare`) is the only step with network access. Its result is cached per
  repo by a hash of the dependency manifests, image and setup script (`envcache/`), so most reviews pay
  only a reflink copy.

## Data model (Postgres)

`webhook_deliveries` (idempotency) · `jobs` (queue) · `reviews` (one per PR head SHA attempt; status,
latency, tokens, cost, counts) · `findings` (every candidate with tier, score, verification transcript,
drop reason) · `comments` (one row per GitHub thread we own, unique on `(repo, pr, fingerprint)`) ·
`feedback` (thumbs up/down per actor, lines_changed, deletions) · `llm_calls` (per stage/model tokens,
cost, latency) · `gh_rate_buckets` (shared token buckets) · `installations`.

## Failure modes and what happens

| Failure | Behaviour |
|---|---|
| Duplicate delivery | Primary-key conflict, `200`-class no-op |
| Worker crash mid-review | Lease expires → job reclaimed with a *new lease token*; the old holder (if merely slow) can no longer complete, fail or heartbeat the job, and aborts at its next checkpoint, so nothing is posted twice |
| Worker shutdown (deploy) | In-flight job is released back to the queue immediately without consuming an attempt; its check run stays open and is reused by the retry |
| Review stops early (superseded, stale, error) | Worktrees removed and the check run completed as `cancelled` in a `finally`; LLM spend is still recorded on the review |
| Symlink in the PR | Never followed: symlinked files are skipped and every host-side read goes through `context.safe_read` (no symlinks, must resolve inside the checkout) |
| Force-push during a review | Group cancelled; worker raises `Cancelled` at next checkpoint; nothing posted |
| GitHub 403/429 rate limit | Bucket blocked until reset/`retry-after`; job retried with that delay |
| GitHub 5xx / network | Retried with jittered exponential backoff (client), then job-level backoff |
| LLM refusal / truncated / invalid JSON | That candidate records an error and is not posted; Stage 1 failure fails the job (retried) |
| Sandbox unavailable | Nothing can be executed: findings are `plausible` only at `unproven_min_confidence` or above, otherwise `unverified` (the optional skeptic pass can veto); dashboard shows tier mix |
| Repo config invalid | Defaults used; problems listed in the review summary |
| Comment's code moved (outdated thread) | Old thread resolved, comment re-posted at the new location under the same fingerprint |

## Security notes

- Untrusted PR code only runs inside the sandbox: `--network none`, `--cap-drop ALL`,
  `no-new-privileges`, memory/CPU/PID limits, tmpfs `/tmp`, wall-clock timeout, throw-away copy of the tree.
- The dependency-install step has network (like any CI) but no credentials: the checkout has no remote
  URL with a token, and no secrets are mounted or passed in the environment.
- `unshare` backend: network-isolated via a user+net namespace, but filesystem isolation is weaker (runs
  as the worker's uid). Use it only where Docker is unavailable.
- PR content is never read through symlinks on the worker host (a PR could link `x.py` to
  `/proc/self/environ` or the private key and get it pasted into prompts).
- Webhook secret, app private key and API keys come from the environment (Fly secrets). The dashboard is
  protected by `DASHBOARD_TOKEN`.
