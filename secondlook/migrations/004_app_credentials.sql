-- GitHub App credentials created through /setup (GitHub's app-manifest flow), so a fresh
-- deployment needs no hand-copied App ID, private key or webhook secret.
CREATE TABLE IF NOT EXISTS app_credentials (
    id              INT PRIMARY KEY DEFAULT 1 CHECK (id = 1),   -- one App per deployment
    app_id          TEXT NOT NULL,
    slug            TEXT NOT NULL,
    private_key     TEXT NOT NULL,
    webhook_secret  TEXT NOT NULL,
    client_id       TEXT,
    client_secret   TEXT,
    html_url        TEXT,
    owner           TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One-time states for the manifest flow (CSRF protection for /setup/callback).
CREATE TABLE IF NOT EXISTS setup_states (
    state       TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
