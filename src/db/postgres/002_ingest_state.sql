-- Per-symbol ingest watermark: the latest filing date we've ingested, so the
-- nightly EDGAR job only re-emits companies that filed something new (making the
-- downstream load + compute incremental).
CREATE TABLE IF NOT EXISTS ingest_state (
    symbol      TEXT PRIMARY KEY,
    last_filed  DATE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
