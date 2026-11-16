-- Second Look: initial schema

CREATE TABLE IF NOT EXISTS installations (
    id              BIGINT PRIMARY KEY,
    account_login   TEXT NOT NULL,
    account_type    TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    suspended_at    TIMESTAMPTZ,
    deleted_at      TIMESTAMPTZ
);

-- Every delivery GitHub sends us, keyed by X-GitHub-Delivery. The primary key
-- is the idempotency guard: GitHub redelivers on timeouts and on manual
-- "redeliver", and we must not enqueue twice.
CREATE TABLE IF NOT EXISTS webhook_deliveries (
    delivery_id     TEXT PRIMARY KEY,
    event           TEXT NOT NULL,
    action          TEXT,
    installation_id BIGINT,
    repo_full_name  TEXT,
    received_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    outcome         TEXT NOT NULL DEFAULT 'accepted'   -- accepted | ignored | enqueued
);

-- Durable job queue (Postgres, FOR UPDATE SKIP LOCKED). Survives restarts;
-- crashed workers' leases expire and the job is retried.
CREATE TABLE IF NOT EXISTS jobs (
    id              BIGSERIAL PRIMARY KEY,
    kind            TEXT NOT NULL,
    payload         JSONB NOT NULL,
    status          TEXT NOT NULL DEFAULT 'queued',     -- queued | running | done | failed | cancelled
    priority        INT NOT NULL DEFAULT 100,
    attempts        INT NOT NULL DEFAULT 0,
    max_attempts    INT NOT NULL DEFAULT 5,
    run_after       TIMESTAMPTZ NOT NULL DEFAULT now(),
    group_key       TEXT,                                -- e.g. "owner/repo#12": newer jobs supersede older ones
    dedup_key       TEXT,
    locked_by       TEXT,
    locked_until    TIMESTAMPTZ,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS jobs_claim_idx ON jobs (status, run_after, priority, id);
CREATE INDEX IF NOT EXISTS jobs_group_idx ON jobs (group_key) WHERE status IN ('queued','running');
CREATE UNIQUE INDEX IF NOT EXISTS jobs_dedup_idx ON jobs (dedup_key) WHERE dedup_key IS NOT NULL;

CREATE TABLE IF NOT EXISTS reviews (
    id              BIGSERIAL PRIMARY KEY,
    job_id          BIGINT REFERENCES jobs(id),
    installation_id BIGINT,
    repo_full_name  TEXT NOT NULL,
    pr_number       INT NOT NULL,
    head_sha        TEXT NOT NULL,
    base_sha        TEXT,
    trigger         TEXT,                                -- opened | synchronize | reopened | manual
    status          TEXT NOT NULL DEFAULT 'queued',      -- queued | running | completed | cancelled | failed | skipped
    status_reason   TEXT,
    superseded_by   BIGINT,
    queued_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    started_at      TIMESTAMPTZ,
    finished_at     TIMESTAMPTZ,
    latency_ms      INT,                                 -- webhook receipt -> review posted
    input_tokens    BIGINT NOT NULL DEFAULT 0,
    output_tokens   BIGINT NOT NULL DEFAULT 0,
    cost_usd        NUMERIC(12,6) NOT NULL DEFAULT 0,
    sandbox_seconds NUMERIC(10,2) NOT NULL DEFAULT 0,
    n_candidates    INT NOT NULL DEFAULT 0,
    n_confirmed     INT NOT NULL DEFAULT 0,
    n_posted        INT NOT NULL DEFAULT 0,
    github_review_id BIGINT,
    config          JSONB,
    error           TEXT
);
CREATE INDEX IF NOT EXISTS reviews_pr_idx ON reviews (repo_full_name, pr_number, id DESC);
CREATE INDEX IF NOT EXISTS reviews_pr_sha_idx ON reviews (repo_full_name, pr_number, head_sha);

CREATE TABLE IF NOT EXISTS findings (
    id              BIGSERIAL PRIMARY KEY,
    review_id       BIGINT NOT NULL REFERENCES reviews(id) ON DELETE CASCADE,
    fingerprint     TEXT NOT NULL,
    path            TEXT NOT NULL,
    line            INT NOT NULL,
    end_line        INT,
    severity        TEXT NOT NULL,                       -- critical | high | medium | low
    category        TEXT,
    title           TEXT NOT NULL,
    body            TEXT,
    reasoning       TEXT,
    scenario        TEXT,
    llm_confidence  REAL,
    tier            TEXT NOT NULL DEFAULT 'unverified',  -- confirmed | plausible | unverified | refuted
    score           REAL,
    verification    JSONB,
    suggestion      TEXT,
    posted          BOOLEAN NOT NULL DEFAULT false,
    dropped_reason  TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS findings_review_idx ON findings (review_id);

-- One row per inline comment thread we own on GitHub. Keyed by a stable
-- fingerprint so a re-review edits/resolves instead of duplicating.
CREATE TABLE IF NOT EXISTS comments (
    id              BIGSERIAL PRIMARY KEY,
    installation_id BIGINT,
    repo_full_name  TEXT NOT NULL,
    pr_number       INT NOT NULL,
    fingerprint     TEXT NOT NULL,
    github_comment_id BIGINT,
    github_node_id  TEXT,
    thread_node_id  TEXT,
    path            TEXT NOT NULL,
    line            INT NOT NULL,
    commit_sha      TEXT NOT NULL,
    body_hash       TEXT NOT NULL,
    finding_id      BIGINT REFERENCES findings(id) ON DELETE SET NULL,
    first_review_id BIGINT,
    last_review_id  BIGINT,
    status          TEXT NOT NULL DEFAULT 'open',        -- open | resolved | deleted
    lines_changed   BOOLEAN,                             -- did the author later modify the flagged lines?
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (repo_full_name, pr_number, fingerprint)
);

CREATE TABLE IF NOT EXISTS feedback (
    id              BIGSERIAL PRIMARY KEY,
    comment_id      BIGINT NOT NULL REFERENCES comments(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,                        -- thumbs_up | thumbs_down | lines_changed | resolved_by_user | reply
    actor           TEXT NOT NULL DEFAULT '',
    value           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (comment_id, kind, actor)
);

CREATE TABLE IF NOT EXISTS llm_calls (
    id              BIGSERIAL PRIMARY KEY,
    review_id       BIGINT REFERENCES reviews(id) ON DELETE CASCADE,
    stage           TEXT NOT NULL,
    model           TEXT NOT NULL,
    input_tokens    INT NOT NULL,
    output_tokens   INT NOT NULL,
    cache_read_tokens INT NOT NULL DEFAULT 0,
    cache_write_tokens INT NOT NULL DEFAULT 0,
    cost_usd        NUMERIC(12,6) NOT NULL,
    latency_ms      INT NOT NULL,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Shared token bucket per installation (works across many worker processes).
CREATE TABLE IF NOT EXISTS gh_rate_buckets (
    installation_id BIGINT PRIMARY KEY,
    tokens          DOUBLE PRECISION NOT NULL,
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    blocked_until   TIMESTAMPTZ
);
