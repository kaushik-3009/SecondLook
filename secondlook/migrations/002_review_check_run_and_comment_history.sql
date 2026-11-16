-- Reuse one check run per review across retries.
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS check_run_id BIGINT;

-- Keep resolved/outdated comment rows (and their feedback) when a finding is
-- re-posted: uniqueness only applies to the *open* thread per fingerprint.
ALTER TABLE comments DROP CONSTRAINT IF EXISTS comments_repo_full_name_pr_number_fingerprint_key;
CREATE UNIQUE INDEX IF NOT EXISTS comments_open_fp_idx
    ON comments (repo_full_name, pr_number, fingerprint) WHERE status = 'open';
