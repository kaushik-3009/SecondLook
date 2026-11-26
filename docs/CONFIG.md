# `.secondlook.yml` reference

Put the file at the repository root. It is read from the PR's **base** commit, so a pull request
cannot change the policy that reviews it. Unknown keys and invalid values never fail a review; they are
reported in the review summary.

```yaml
enabled: true

# Only post findings at or above this severity: low | medium | high | critical
severity_threshold: medium

# Minimum confidence tier to post:
#   confirmed  - only bugs proven by a failing test (highest precision)
#   plausible  - also findings that could not be executed, at unproven_min_confidence or above
#   unverified - everything that survives filtering (not recommended)
min_tier: plausible

# Hard cap on inline comments per PR (highest score first)
max_comments: 5

# Globs (** = any depth). Docs, lockfiles, vendored and generated files are ignored by default.
ignore_paths:
  - "migrations/**"
  - "**/*_pb2.py"

# A bug that couldn't be proven by running a test is posted only at this model confidence or above.
# (Proven bugs are always eligible; suspicions refuted by a passing test never are.)
unproven_min_confidence: 0.85

# Second, recall-focused pass (boundaries, error paths, null handling, ordering). One extra model call.
deep_review: false

# List suspicions that weren't posted (with the reason) in a collapsed section of the review summary
show_unproven: true

# Model-free checks, posted as confirmed bugs: changed Python, Go or JavaScript files that no longer
# parse, and Python names the change uses without defining or importing them
static_checks: true

# Run the project's own tests near the change on the PR and on its base (Python, Go, and JS/TS with
# jest, vitest or mocha). A test that passes before and fails after is posted as a confirmed bug,
# with no model call.
existing_tests: true

# Run the project's type checker on both branches: tsc (with a tsconfig.json), go vet, and mypy (when
# the project configures it). Errors the change introduces on changed lines are posted as confirmed.
type_checks: true

# Before dropping a suspicion because its test passed, require a second, differently-angled test to
# pass too. About one extra model call per dropped suspicion.
double_check_refutations: false

# Let the model run a short probe script against the PR code before writing each test, so its
# expectations start from real behaviour. About one extra model call and sandbox run per suspicion.
explore: false

# Kinds of comment never to post (the `category` shown on each comment)
ignore_categories: []

# Go quiet on unproven kinds of comment this repository's team keeps dismissing (👎 or deleted at
# least 3 times, 3x more often than 👍 or fixed). Comments proven by a test always post.
learn_from_feedback: true

# Suggest fixes as GitHub suggestion blocks when the fix fits the commented lines
suggestions: true

skip_drafts: true
skip_authors: ["dependabot[bot]", "renovate[bot]"]

# Free text handed to the reviewer as repository conventions
conventions: |
  Errors are returned, never panicked, outside main packages.
  All public functions validate their arguments.

# Custom rules: violations are reported like bugs (category `custom-rule`)
rules:
  - id: no-print
    description: Library code must use the logging module, never print().
    severity: low
    paths: ["src/**"]
  - id: tz-aware
    description: datetime objects must be timezone-aware; never call datetime.utcnow().
    severity: medium

# Verification sandbox
sandbox:
  enabled: true
  image: python:3.12-slim            # default chosen per language
  setup: "pip install -e .[test]"    # runs WITH network, cached by a hash of the dependency manifests
  timeout: 180                       # seconds per test run (runs have NO network)
  test_command: "pytest -q {test_file}"   # optional; {test_file} is the generated test's path
  env:                               # extra environment for test runs
    DATABASE_URL: postgres://postgres:test@db:5432/postgres
  services:                          # containers the tests can reach by name (Docker only)
    - name: db
      image: postgres:16
      env: { POSTGRES_PASSWORD: test }
      ready: pg_isready -U postgres  # polled inside the service until it succeeds
      wait_timeout: 60               # seconds to wait for `ready`
    - name: cache
      image: redis:7
      command: redis-server --save ""   # optional: override the image's command
```

You rarely need to write the `sandbox` section by hand. If the repository has a `docker-compose.yml`,

```bash
secondlook suggest-config .          # print a draft
secondlook suggest-config . --write  # write .secondlook.yml (never overwrites)
```

turns its database, cache and queue services into sandbox services with readiness checks, and copies the
environment variables your app uses to reach them. Services built from source are left out: tests import your
code directly.

Services share a private Docker network with the test container. The network is *internal*: tests reach
`db:5432` and `cache:6379`, but nothing on the internet. Every run gets fresh containers, removed afterwards.

Default sandbox images and setup commands per language live in `secondlook/sandbox.py`
(`DEFAULT_IMAGES`, `DEFAULT_SETUP`). Python gets a venv with the project installed editable plus
pytest; Go downloads modules and pre-compiles tests (repos without `go.mod` get one); JavaScript and
TypeScript install with npm, yarn or pnpm, chosen from the lockfile, with install scripts disabled;
Java uses Maven or Gradle.

## Commands on a pull request

| Comment | What it does |
|---|---|
| `@second-look review` | Review the pull request again (maintainers) |
| `@second-look add test` | Reply to a confirmed comment: the test that proved the bug is committed to the branch |
