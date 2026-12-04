-- Ownership / insider / short-interest gold tables (EDGAR 13F, Form 4, 13D/13G;
-- FINRA short interest). PIT: always filter on `filed` (13F lags up to 45 days).

CREATE TABLE IF NOT EXISTS institutional_holdings (
    holder_cik UInt64, holder_name LowCardinality(String),
    symbol LowCardinality(String), cusip FixedString(9),
    issuer String,                              -- nameOfIssuer, for CUSIP->ticker resolution
    period_end Date, shares Float64, value Float64,
    filed Date, ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, period_end, holder_cik);

CREATE TABLE IF NOT EXISTS short_interest (
    symbol LowCardinality(String), settlement_date Date,
    short_interest UInt64, avg_daily_volume UInt64, days_to_cover Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, settlement_date);

-- The sort key carries code, price and shares because one insider genuinely
-- transacts several times in a day: NVIDIA's CFO reported 715 shares at 172.01
-- and 18,020 at 175.78 on the same date. Keyed on (symbol, txn_date,
-- insider_name) alone, ReplacingMergeTree kept one of them and 39% of a bulk
-- load disappeared on merge.
--
-- It also carries ownership (D direct, I indirect): a director bought 18,072 ANT
-- shares at $83 directly and another 18,072 at $83 through a spouse in one
-- Form 4, and without it in the key the two rows were one. The accession is a
-- plain column, not part of the key: a 4/A restates a Form 4's trades under
-- another accession and must merge with them. A database built before this
-- is altered in place by 057, which this table already matches.
CREATE TABLE IF NOT EXISTS insider_transactions (
    symbol LowCardinality(String), insider_name String,
    insider_role LowCardinality(String),
    txn_date Date, code LowCardinality(String),
    shares Float64, price Float64, value Float64,
    filed Date, ingested_at DateTime DEFAULT now(),
    ownership LowCardinality(String),
    accession String
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, txn_date, insider_name, code, price, shares, ownership);

CREATE TABLE IF NOT EXISTS activist_positions (
    symbol LowCardinality(String), filer_name String,
    filing_type LowCardinality(String),
    pct_of_class Float64, shares Float64,
    event_date Date, filed Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, filed, filer_name);
