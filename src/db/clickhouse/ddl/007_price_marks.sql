-- Quarter-end price marks derived from 13F filings.
--
-- Every 13F holding reports both a market value and a share count for the same
-- quarter-end, so value/shares is that filer's arithmetic on the closing price.
-- The median across filers recovers the close itself — validated against 8,200
-- symbol-quarters at a median error of 0.0000% and p95 of 0.0026%.
--
-- Why a table of its own rather than rows in eod_bars:
--   * a mark is one closing price, not a bar; it has no open, high, low or
--     volume, and writing zeros into those columns would state a falsehood.
--   * eod_bars holds vendor-scraped prices we may not redistribute. These come
--     from public-domain filings and may be. Keeping the two apart is what lets
--     the serving layer answer "may this customer receive it" per row.
--
-- Prices here are AS TRADED, never split-adjusted: they are the price at which
-- that quarter's reported share counts and earnings actually applied. That is
-- the correct pairing for as-reported fundamentals — a retroactively adjusted
-- close would produce a P/E that no one could have observed.
CREATE TABLE IF NOT EXISTS price_marks (
    symbol       LowCardinality(String),
    dt           Date,
    close        Float64,
    filers       UInt32,          -- how many filers the median was taken over
    spread       Float64,         -- interquartile spread / median: filer disagreement
    source       LowCardinality(String),
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt);
