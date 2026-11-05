-- Earnings dates from SEC filings: when each period's results came out, and
-- when the next are expected. Public domain, so resellable, unlike the vendor
-- calendars (Finnhub, Yahoo) the dashboard used before.
--
-- A release is the Item 2.02 8-K furnishing the earnings press release, or,
-- for a company that issues none, the 10-Q/10-K itself; for a foreign filer,
-- the first 6-K that releases the period's results (`ingest/sixk_releases`).
-- EDGAR's acceptance stamp dates it and gives the session (bmo / dmh / amc,
-- US Eastern).
CREATE TABLE IF NOT EXISTS earnings_releases (
    symbol          LowCardinality(String),
    cik             UInt64,
    period_end      Date,
    fiscal_period   LowCardinality(String),   -- 'Q' or 'FY'
    released_at     DateTime,                 -- US Eastern, naive
    release_date    Date,
    session         LowCardinality(String),
    form            LowCardinality(String),   -- '8-K' or '6-K' when a release was furnished
    accession       String,
    inferred_period UInt8,                    -- 1: results out, report not yet filed
    computed_at     DateTime,
    ingested_at     DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (symbol, period_end);

-- Projected, not confirmed: the same quarter a year earlier carried forward
-- (period end one fiscal year on, same lag, same weekday, same session). Each
-- run replaces a filer's projections; readers take the newest run per symbol
-- and drop any period already in earnings_releases.
CREATE TABLE IF NOT EXISTS earnings_projections (
    symbol           LowCardinality(String),
    cik              UInt64,
    period_end       Date,
    fiscal_period    LowCardinality(String),
    expected_date    Date,
    session          LowCardinality(String),
    method           LowCardinality(String),  -- 'same_quarter' | 'latest_lag' (was 'median_lag')
    basis_period_end Date,
    basis_released   Date,
    computed_at      DateTime,
    ingested_at      DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (symbol, period_end);
