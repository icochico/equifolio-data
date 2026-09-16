-- Per-stock options sentiment: put/call ratios and implied-volatility levels.
--
-- The one sentiment input that cannot be reconstructed. Everything else a
-- per-stock fear gauge needs — RSI, realised volatility, 52-week position,
-- momentum — is recomputable for any past date from `eod_bars`. An option chain
-- is a snapshot: a day not captured is gone. Hence one row per symbol per day,
-- accumulating from the day this table was created rather than backfillable.
--
-- Aggregates, not the chain. A chain is ~1.5MB per symbol per day and yields
-- the handful of numbers below; keeping the raw payload for a few hundred names
-- would cost hundreds of GB a year. `contracts` and `payload_bytes` are carried
-- so a thin or truncated day stays identifiable after the fact.
--
-- Licensing: CBOE delayed quotes are vendor data, display-use only. Aggregating
-- them does not make them redistributable — treat as `redistributable=False`,
-- the same as `eod_bars`.
CREATE TABLE IF NOT EXISTS options_sentiment (
    symbol            LowCardinality(String),
    dt                Date,
    spot              Float64,

    -- Ratios are Nullable rather than 0: an empty denominator means "nothing
    -- traded on that side", which is not a ratio of zero.
    put_call_volume   Nullable(Float64),  -- today's put volume / call volume
    put_call_oi       Nullable(Float64),  -- open interest, the slower-moving read
    put_volume        Float64,
    call_volume       Float64,
    put_open_interest Float64,
    call_open_interest Float64,

    -- At-the-money IV within a 5% band of spot, so a $5 stock and a $500 stock
    -- are measured on comparable contracts.
    iv_atm_put        Nullable(Float64),
    iv_atm_call       Nullable(Float64),
    iv_median_put     Nullable(Float64),
    iv_median_call    Nullable(Float64),
    -- Put IV above call IV at the same moneyness is the market paying up for
    -- downside protection: the clearest per-stock read of fear available.
    iv_skew           Nullable(Float64),

    contracts         Int64,
    payload_bytes     Int64,
    source            LowCardinality(String),
    ingested_at       DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(dt)
ORDER BY (symbol, dt);
