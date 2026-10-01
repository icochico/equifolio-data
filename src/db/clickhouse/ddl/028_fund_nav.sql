-- What a closed-end fund is worth per share, so its premium or discount to
-- what it holds can be read (see src/ingest/fund_nav.py).
--
-- fund_filings: net and total assets of every fund at every period it files
-- N-PORT. fund_nav: NAV per share as the fund itself reports it.
CREATE TABLE IF NOT EXISTS fund_filings (
    fund_series_id  LowCardinality(String),
    fund_name       String,
    period_end      Date,
    net_assets      Nullable(Float64),
    total_assets    Nullable(Float64),
    ingested_at     DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (fund_series_id, period_end);

CREATE TABLE IF NOT EXISTS fund_nav (
    fund_series_id      LowCardinality(String),
    as_of               Date,
    nav_per_share       Float64,
    shares_outstanding  Nullable(Float64),
    source              LowCardinality(String),   -- report, xbrl:<form>
    ingested_at         DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (fund_series_id, as_of, source);
