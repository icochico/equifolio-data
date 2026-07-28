-- Link API keys to their Stripe customer so subscription webhooks can adjust the
-- plan for the right keys (upgrade on checkout, downgrade on cancellation).
ALTER TABLE api_keys ADD COLUMN IF NOT EXISTS stripe_customer_id TEXT;
CREATE INDEX IF NOT EXISTS api_keys_customer_idx ON api_keys (stripe_customer_id);
CREATE INDEX IF NOT EXISTS api_keys_email_idx ON api_keys (email);
