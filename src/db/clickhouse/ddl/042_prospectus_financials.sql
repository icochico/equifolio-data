-- A new listing's figures that its XBRL does not hold: the IPO prospectus's
-- own statements (annual, interim quarter, year-to-date, balance sheet), each
-- checked against the 10-Qs where they overlap, and the 10-Qs' six- and
-- nine-month flows, which financials_std cannot split into quarters.
-- period_type: annual | quarterly | ytd6 | ytd9 | instant. Read by
-- /v1/fundamentals for a year after ipo_date, below financials_std. Its
-- years, quarters, balance sheets and share count are also bridged into
-- financials_std (prospectus_financials.bridge), and its as-adjusted balance
-- is a new listing's valuation snapshot row (compute._ipo_balance_sql) and
-- its ratings balance (ratings/features.fs_facts_sql).
-- See src/transform/prospectus_financials.py.
CREATE TABLE IF NOT EXISTS prospectus_financials (
    symbol       LowCardinality(String),
    cik          UInt64,
    accession    String,
    ipo_date     Date,
    source       LowCardinality(String),
    period_end   Date,
    months       UInt8,
    period_type  LowCardinality(String),
    field        LowCardinality(String),
    value        Float64,
    filed        Date,
    first_filed  Date,
    as_of        Date,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(as_of)
ORDER BY (symbol, field, period_type, period_end);
