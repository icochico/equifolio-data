-- A new listing's reportable segments (ASC 280 / ASU 2023-07), from the XBRL
-- of its 10-Qs and 10-Ks since the IPO, and the listed companies each segment
-- competes with. Fair value values a multi-segment new listing as the sum of
-- its parts. See src/transform/segment_financials.py.
CREATE TABLE IF NOT EXISTS segment_financials (
    symbol        LowCardinality(String),
    cik           UInt64,
    accession     String,
    form          LowCardinality(String),
    filed         Date,
    segment       String,
    member        String,
    period_start  Date,
    period_end    Date,
    months        UInt8,
    field         LowCardinality(String),
    value         Float64,
    as_of         Date,
    ingested_at   DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(as_of)
ORDER BY (symbol, segment, field, period_end, months);

CREATE TABLE IF NOT EXISTS segment_peers (
    symbol      LowCardinality(String),
    segment     String,
    peer        LowCardinality(String),
    similarity  Float64,
    basis       LowCardinality(String),
    as_of       Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(as_of)
ORDER BY (symbol, segment, peer);
