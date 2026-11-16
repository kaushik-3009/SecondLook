# Operations runbook

## Signals to watch

| Signal | Where | Healthy | Action if not |
|---|---|---|---|
| Oldest queued job age | dashboard header, `secondlook_queue_oldest_seconds` | < 60 s | Scale workers (`fly scale count worker=N`); check worker logs for crash loops |
| Dead-lettered jobs | dashboard header, `jobs.status='failed'` | 0 | `SELECT id, kind, last_error FROM jobs WHERE status='failed' ORDER BY id DESC LIMIT 20` |
| Review latency p95 | dashboard tile | < 10 min | Usually sandbox setup (cold env cache) or LLM latency; see per-stage table |
| Cost per PR p95 | dashboard tile | stable | Large PRs → lower `max_candidates_to_verify` or the effort level |
| Dismiss rate | dashboard tile | low and falling | Read 👎 comments on `/reviews/{id}`; tighten `min_tier: confirmed` for noisy repos |

## Common tasks

**Re-run a failed job**
```sql
UPDATE jobs SET status='queued', run_after=now(), attempts=0 WHERE id = <id>;
```

**Force a review of a PR**: comment `@second-look review` on it (owners/members/collaborators only).

**A repo is too noisy**: in its `.secondlook.yml` set `min_tier: confirmed` and `max_comments: 2`.

**GitHub rate limit hit**: the bucket for the installation is blocked until GitHub's reset time; jobs retry
on their own. Inspect with `SELECT * FROM gh_rate_buckets`. To make the app more conservative, lower
`GH_BUCKET_REFILL_PER_SEC` (default 1.2/s ≈ 4300/h per installation).

**Cancel everything for a PR**
```sql
UPDATE jobs SET status='cancelled' WHERE group_key = 'review:owner/repo#123' AND status IN ('queued','running');
```

**Disk full on the worker**: delete `/data/work/envcache/*` (rebuilt on demand) and stale mirrors in
`/data/work/mirrors/`; `docker system prune -af` for images.

**Rotate secrets**: `fly secrets set GITHUB_WEBHOOK_SECRET=…` (update the App settings at the same
moment; deliveries in between fail signature checks and can be redelivered from the App's Advanced tab).

## Deploys and rollbacks

`fly deploy` rolls machines one by one. Workers get SIGTERM: they stop claiming, the in-flight review sees
`Cancelled` at its next checkpoint, and its lease expires so another worker picks the job up. Roll back with
`fly releases` → `fly deploy --image <previous>`. Migrations are additive (`CREATE … IF NOT EXISTS`);
never drop columns in the same release that stops using them.

## Data retention

`webhook_deliveries` older than 30 days are deleted by the scheduler tick. Findings and feedback are kept;
they are the evaluation record for the live accept-rate numbers.
