-- The Overview ratings (transform/ratings/run.py), one row per symbol, rating
-- and day, so a rating's history accumulates. `factors` is JSON: each input's
-- value, its sector percentile where it has one, and its signed impact on
-- the rating. `valuation_inputs` carries the sector-relative yield
-- percentiles the API's Valuation rating combines with the live fair value.
CREATE TABLE IF NOT EXISTS ratings (
    symbol LowCardinality(String),
    rating LowCardinality(String),
    as_of Date,
    score Nullable(Float64),
    prediction Nullable(Float64),
    model_version UInt16,
    not_rated_reason String DEFAULT '',
    factors String DEFAULT '[]',
    computed_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (symbol, rating, as_of);
