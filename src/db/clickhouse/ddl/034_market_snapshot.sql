-- One row per symbol and day: the latest resellable close and the valuation
-- at it (src/transform/market_snapshot.py), for the fair value, which may not
-- read a vendor's price. Built from IEX HIST, SEC fails-to-deliver and 13F
-- marks only: never from eod_bars.
CREATE TABLE IF NOT EXISTS market_snapshot (
    symbol                 LowCardinality(String),
    as_of                  Date,
    price                  Nullable(Float64),
    price_date             Nullable(Date),
    price_source           LowCardinality(String),
    market_cap             Nullable(Float64),
    enterprise_value       Nullable(Float64),
    pe                     Nullable(Float64),
    ps                     Nullable(Float64),
    pfcf                   Nullable(Float64),
    ev_ebitda              Nullable(Float64),
    ev_revenue             Nullable(Float64),
    price_to_book          Nullable(Float64),
    volatility_1y          Nullable(Float64),
    forward_revenue_growth Nullable(Float64),
    forward_revenue_source LowCardinality(String),
    ingested_at            DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, as_of)
PARTITION BY toYYYYMM(as_of);
