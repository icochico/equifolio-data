-- Core serving tables (loaded from silver Parquet). Idempotent via ReplacingMergeTree.

CREATE TABLE IF NOT EXISTS eod_bars (
    symbol       LowCardinality(String),
    dt           Date,
    open Float64, high Float64, low Float64, close Float64,
    volume       UInt64,
    adj_close    Float64,
    source       LowCardinality(String),
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt)
PARTITION BY toYYYYMM(dt);

CREATE TABLE IF NOT EXISTS crypto_ohlcv (
    exchange LowCardinality(String),
    pair     LowCardinality(String),
    interval LowCardinality(String),
    ts       DateTime,
    open Float64, high Float64, low Float64, close Float64,
    volume Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (exchange, pair, interval, ts)
PARTITION BY toYYYYMM(ts);

-- Raw point-in-time XBRL facts from EDGAR companyfacts (source of truth for gold).
CREATE TABLE IF NOT EXISTS fundamentals (
    cik        UInt64,
    symbol     LowCardinality(String),
    concept    LowCardinality(String),
    unit       LowCardinality(String),
    period_end Date,
    fy         UInt16, fp LowCardinality(String),
    value      Float64,
    filed      Date,
    form       LowCardinality(String),
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, concept, period_end, filed);

CREATE TABLE IF NOT EXISTS fx_rates (
    base LowCardinality(String), quote LowCardinality(String),
    dt Date, rate Float64,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (base, quote, dt);
