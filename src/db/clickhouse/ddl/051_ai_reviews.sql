-- One row per AI review run of a stock (its status, the result, usage and cost).
-- Written by the API (equifolio-api), through the admin endpoints, because the review
-- loop runs there; findata only stores the rows. A run updates its row as it goes: the
-- newest updated_at per (symbol, review_id) wins (ReplacingMergeTree).
CREATE TABLE IF NOT EXISTS ai_reviews (
    review_id String,
    symbol LowCardinality(String),
    model String,
    status LowCardinality(String),
    started_at DateTime64(3, 'UTC'),
    finished_at Nullable(DateTime64(3, 'UTC')),
    price_at_review Nullable(Float64),
    used_restricted_inputs UInt8,
    result String DEFAULT '{}',
    usage String DEFAULT '{}',
    cost_usd Nullable(Float64),
    step_timings String DEFAULT '{}',
    error String DEFAULT '',
    updated_at DateTime64(3, 'UTC')
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (symbol, review_id);
