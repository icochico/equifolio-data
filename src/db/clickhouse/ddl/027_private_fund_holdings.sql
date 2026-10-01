-- Private holdings of listed venture funds (Robinhood Ventures Fund I, the
-- Fundrise Innovation Fund, Destiny Tech100), kept rather than dropped.
--
-- A private position has no CUSIP, so the N-PORT ingest keys it on a synthetic
-- "~xxxxxxxx" id from the security's title; these columns say what it is.
ALTER TABLE etf_holdings ADD COLUMN IF NOT EXISTS asset_cat LowCardinality(String);       -- EC, EP, OTHER, STIV (cash)
ALTER TABLE etf_holdings ADD COLUMN IF NOT EXISTS title String;                           -- the security: "(Series L Preferred Stock)"
ALTER TABLE etf_holdings ADD COLUMN IF NOT EXISTS fair_value_level LowCardinality(String); -- 1, 2, 3 or ""
ALTER TABLE etf_holdings ADD COLUMN IF NOT EXISTS restricted UInt8;
ALTER TABLE etf_holdings ADD COLUMN IF NOT EXISTS country LowCardinality(String);

-- The company behind each holding vehicle, resolved from the fund's own
-- shareholder report (see src/ingest/fund_vehicles.py).
CREATE TABLE IF NOT EXISTS fund_vehicles (
    fund_series_id  LowCardinality(String),
    holding_cusip   FixedString(9),
    vehicle         String,
    company         String,
    method          LowCardinality(String),   -- report-value, same-value
    period_end      Date,
    ingested_at     DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (fund_series_id, holding_cusip);
