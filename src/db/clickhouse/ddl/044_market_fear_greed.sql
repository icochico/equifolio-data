-- The market-wide Fear & Greed Index, one row per S&P 500 session
-- (src/transform/market_fear_greed.py).
--
-- Six signals: the S&P 500 vs its 125-session average, 52-week highs minus
-- lows, the share of stocks above their 200-session average, the VIX vs its
-- 50-session average, universe put/call open interest, and SPY's 20-session
-- return minus IEF's. Each `<signal>` is the raw reading; `<signal>_score` is
-- its percentile (0 fear, 100 greed) against its own previous 756 sessions,
-- NULL with fewer than 252. `score` is their average, `confidence` the share
-- of the six that reported.
--
-- Licensing: computed from Yahoo bars and Cboe delayed quotes, so not
-- redistributable (registered in api/licensing.py), like `price_analytics`.
CREATE TABLE IF NOT EXISTS market_fear_greed (
    dt                    Date,
    score                 Nullable(Float64),
    label                 LowCardinality(String),
    confidence            Float64,
    momentum_125d         Nullable(Float64),
    momentum_125d_score   Nullable(Float64),
    strength_52w          Nullable(Float64),
    strength_52w_score    Nullable(Float64),
    breadth_200d          Nullable(Float64),
    breadth_200d_score    Nullable(Float64),
    vix_vs_50d            Nullable(Float64),
    vix_vs_50d_score      Nullable(Float64),
    put_call_oi           Nullable(Float64),
    put_call_oi_score     Nullable(Float64),
    safe_haven_20d        Nullable(Float64),
    safe_haven_20d_score  Nullable(Float64),
    universe_n            UInt32,
    computed_at           DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY dt;
