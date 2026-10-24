-- Fair values and the value-quality score, one current row per (symbol, source).
-- Written by the API (equifolio-api), through PUT /v1/admin/fair-values and
-- POST /v1/admin/fair-values/delete, never by a findata job: the model run and the AI
-- review both live in the API, which owns the numbers; findata only stores and serves them.
-- source is 'model' (the model's own estimate) or 'review' (the reviewed one); a review
-- never overwrites the model's row. A newer computed_at replaces the older row
-- (ReplacingMergeTree); a row with deleted = 1 is a tombstone that hides the symbol.
-- payload is the FairValue JSON; the typed columns beside it exist for filtering and ordering.
CREATE TABLE IF NOT EXISTS fair_values (
    symbol LowCardinality(String),
    source LowCardinality(String),
    review_id String DEFAULT '',
    payload String,
    fair_value Nullable(Float64),
    upside_pct Nullable(Float64),
    verdict String DEFAULT '',
    confidence String DEFAULT '',
    reliable UInt8,
    model_version UInt16,
    vq_score Nullable(Int64),
    vq_fifth Nullable(Int64),
    deleted UInt8 DEFAULT 0,
    computed_at DateTime64(3, 'UTC')
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (symbol, source);
