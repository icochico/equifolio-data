-- Gold / derived tables (built from silver + fundamentals via the normalization
-- and derived-metrics engine). See metrics/registry/ for definitions.

CREATE TABLE IF NOT EXISTS financials_std (
    symbol       LowCardinality(String),
    cik          UInt64,
    statement    LowCardinality(String),
    period_end   Date,
    period_type  LowCardinality(String),
    fy UInt16, fp LowCardinality(String),
    field        LowCardinality(String),
    value        Float64,
    filed        Date,
    map_version  LowCardinality(String),
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
-- `period_type` is part of the key, and must be. A 10-K carries the fourth
-- quarter and the full year as two facts sharing one period end and one filing
-- date; keyed without it, the ReplacingMergeTree treats them as versions of the
-- same row and keeps one. 6,512 such pairs appeared in the first 2,500 filers
-- alone once quarters were classified by duration rather than by `fp`.
-- Changing a sort key needs a rebuild, not an ALTER: drop the table, re-apply
-- DDL and reload from silver (`rebuild-clickhouse`).
ORDER BY (symbol, statement, period_end, period_type, field, filed);
-- No partition key. Every read is one company across its whole history, and
-- monthly partitions made each one probe hundreds of them (400 partitions,
-- 838 parts, 0.1-0.4 s a read). Existing tables were rebuilt by
-- scripts/repartition.py.

CREATE TABLE IF NOT EXISTS shares_outstanding (
    symbol LowCardinality(String), period_end Date,
    basic Float64, diluted Float64, filed Date,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, period_end, filed);

CREATE TABLE IF NOT EXISTS metrics (
    symbol LowCardinality(String), dt Date,
    market_cap Float64, enterprise_value Float64,
    pe Float64, pb Float64, ps Float64, ev_ebitda Float64, ev_sales Float64,
    gross_margin Float64, operating_margin Float64, net_margin Float64,
    roe Float64, roa Float64, roic Float64,
    current_ratio Float64, quick_ratio Float64, debt_to_equity Float64,
    dividend_yield Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt)
PARTITION BY toYYYYMM(dt);

CREATE TABLE IF NOT EXISTS corporate_actions (
    symbol LowCardinality(String), dt Date,
    kind LowCardinality(String),
    amount Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt, kind);

-- Registry-keyed long store: the extended catalog + what the formula engine
-- compiles against.
CREATE TABLE IF NOT EXISTS metric_values (
    symbol LowCardinality(String),
    metric LowCardinality(String),
    dt Date,
    period_type LowCardinality(String),
    value Float64,
    map_version LowCardinality(String),
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
-- period_type is in the key: a TTM row, a quarterly row and an annual row can
-- share a date, and without it one replaced the other on merge (an existing
-- table is rekeyed by scripts/rekey_metric_values.py).
ORDER BY (metric, symbol, period_type, dt);
-- No partition key, for the same reason as financials_std.
