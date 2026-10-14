-- Shares outstanding per listed class of stock, for companies whose 10-Q / 10-K
-- cover names more than one class (src/ingest/class_shares.py).
--
-- The cover-page count in financials_std is the total across classes, and a
-- 13F position is a holding of one class: Fluence's 184.6M total covers 143.2M
-- Class A shares (FLNC) and 41.4M unlisted Class B-1. `shares / total_shares`
-- is the listed class's share of the total, which institutional_ownership_pct
-- applies to the total it interpolates. A symbol with no row is one class.
CREATE TABLE IF NOT EXISTS class_shares (
    symbol        LowCardinality(String),
    cik           UInt64,
    class_name    String,
    shares        Float64,
    total_shares  Float64,
    as_of         Date,
    accession     String,
    filed         Date,
    ingested_at   DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, as_of);
