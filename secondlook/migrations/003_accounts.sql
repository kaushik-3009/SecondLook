-- Billing: one account per GitHub App installation.
CREATE TABLE IF NOT EXISTS accounts (
    installation_id        BIGINT PRIMARY KEY,
    plan                   TEXT NOT NULL DEFAULT 'free',     -- free | team | enterprise
    status                 TEXT NOT NULL DEFAULT 'active',   -- active | past_due | canceled
    stripe_customer_id     TEXT,
    stripe_subscription_id TEXT,
    updated_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Whether a review was of a private repository (quotas apply to private repositories only).
ALTER TABLE reviews ADD COLUMN IF NOT EXISTS private BOOLEAN;

-- Processed Stripe events, so a redelivered webhook is applied once.
CREATE TABLE IF NOT EXISTS stripe_events (
    id          TEXT PRIMARY KEY,
    type        TEXT NOT NULL,
    received_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
