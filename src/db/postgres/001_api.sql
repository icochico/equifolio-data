-- Postgres: operational/relational data (not time series). Users/keys/plans,
-- symbol master, and job-run bookkeeping. Applied via Alembic in M4/M6.

CREATE TABLE IF NOT EXISTS api_keys (
    key_hash    TEXT PRIMARY KEY,          -- sha256 of the shown-once key
    plan        TEXT NOT NULL DEFAULT 'free',
    email       TEXT,
    active      BOOLEAN NOT NULL DEFAULT true,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS symbols (
    ticker      TEXT PRIMARY KEY,
    cik         BIGINT NOT NULL,
    name        TEXT,
    exchange    TEXT,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS symbols_cik_idx ON symbols (cik);

CREATE TABLE IF NOT EXISTS job_runs (
    id          BIGSERIAL PRIMARY KEY,
    job         TEXT NOT NULL,             -- e.g. 'ingest:stooq_eod'
    run_date    DATE NOT NULL,
    status      TEXT NOT NULL,             -- 'ok' | 'error' | 'rate_limited'
    rows        INTEGER,
    message     TEXT,
    started_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    finished_at TIMESTAMPTZ
);
