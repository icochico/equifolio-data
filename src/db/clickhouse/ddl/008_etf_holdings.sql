-- Fund portfolio holdings from SEC Form N-PORT, and the share-class ticker map
-- that makes them addressable.
--
-- A fund is identified by a series id; its tickers are share classes of that
-- series. Keeping them apart is not normalisation for its own sake — series to
-- ticker has no single right answer (a fund has A/C/I/ETF classes that all hold
-- the same portfolio), while ticker to series does.
CREATE TABLE IF NOT EXISTS etf_holdings (
    fund_series_id  LowCardinality(String),
    fund_name       String,
    period_end      Date,
    holding_ticker  LowCardinality(String),   -- resolved from CUSIP, "" when unmapped
    holding_cusip   FixedString(9),
    issuer          String,
    shares          Float64,
    value           Float64,
    pct             Float64,                  -- percent of the fund's net assets
    ingested_at     DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (fund_series_id, period_end, holding_cusip);

CREATE TABLE IF NOT EXISTS fund_tickers (
    ticker      LowCardinality(String),
    series_id   LowCardinality(String),
    class_id    LowCardinality(String),
    cik         UInt64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (ticker, series_id, class_id);
