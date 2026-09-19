-- Ordinary shares per US-traded depositary share, read from each foreign
-- issuer's latest 20-F / 40-F (src/ingest/adr_ratio.py).
--
-- Fundamentals are per ORDINARY share; the price of an ADS is per depositary
-- share. Valuation divides the share count by `ratio` and multiplies EPS by it
-- so price and fundamentals describe the same security. A symbol with no row
-- is treated as ratio 1 — what every reader assumed before this table existed.
--
-- basis: 'cover' (stated on the cover page), 'text' (stated in the body; the
-- most-stated value), 'direct' (no depositary shares: ratio 1 by statement).
-- evidence keeps the sentence the ratio was read from, so it can be audited.
CREATE TABLE IF NOT EXISTS adr_ratios (
    symbol       LowCardinality(String),
    cik          UInt64,
    ratio        Float64,
    basis        LowCardinality(String),
    evidence     String,
    accession    String,
    filed        Date,
    fetched_at   DateTime,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY symbol;
