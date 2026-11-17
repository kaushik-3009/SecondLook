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
  env:                               # extra environment for test runs
    DATABASE_URL: postgres://postgres:test@db:5432/postgres
  services:                          # containers the tests can reach by name (Docker only)
    - name: db
      image: postgres:16
      env: { POSTGRES_PASSWORD: test }
      ready: pg_isready -U postgres  # polled inside the service until it succeeds
    - name: cache
      image: redis:7
```

Services share a private Docker network with the test container. The network is *internal*: tests reach
`db:5432` and `cache:6379`, but nothing on the internet. Every run gets fresh containers, removed afterwards.

Default sandbox images and setup commands per language live in `secondlook/sandbox.py`
(`DEFAULT_IMAGES`, `DEFAULT_SETUP`). Python gets a venv with the project installed editable plus
pytest; Go downloads modules and pre-compiles tests (repos without `go.mod` get one); Node runs
`npm ci --ignore-scripts`.

Maintainers can request a fresh review by commenting `@second-look review` on the PR.
