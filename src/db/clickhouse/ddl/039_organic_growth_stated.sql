-- Organic revenue growth as each company states it in its earnings release
-- (8-K Item 2.02 / 7.01 exhibit; src/ingest/organic_growth.py). Non-GAAP and
-- the company's own definition, so `words` keeps the sentence it was read
-- from, number verbatim. One row per (filing, period type): a fourth-quarter
-- release can state both the quarter and the year. value_pct is in percent,
-- negative for a decline. Filings are public domain, so resellable.
CREATE TABLE IF NOT EXISTS organic_growth_stated (
    symbol       LowCardinality(String),
    cik          UInt64,
    accession    String,
    filed        Date,
    period_end   Date,
    period_type  LowCardinality(String),   -- 'quarterly' | 'annual'
    value_pct    Float64,
    words        String,
    url          String,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
-- period_end is not in the key: it is derived from the latest filed period end,
-- so a re-run after the 10-Q lands dates the same release differently; the
-- latest ingest's date must replace the earlier row, not sit beside it.
ORDER BY (symbol, period_type, accession);
