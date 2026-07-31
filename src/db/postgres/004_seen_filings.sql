-- Accessions already ingested by the real-time poller, so a restart (or an
-- overlapping poll) never re-ingests the same filing.
CREATE TABLE IF NOT EXISTS seen_filings (
    accession   TEXT PRIMARY KEY,
    form        TEXT,
    cik         TEXT,
    filed       DATE,
    ingested_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS seen_filings_ingested_idx ON seen_filings (ingested_at DESC);
