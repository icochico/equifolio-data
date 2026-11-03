-- Macro series, point in time (spec docs/superpowers/specs/2026-11-03-macro-series-design.md §4).
--
-- macro_series is the catalog, rewritten from src/ingest/macro_series.SERIES on each run.
-- macro_observations keeps every vintage of a value: a revision is a new row
-- (series_id, period, vintage), never an overwrite. "As known on D" is, per period, the
-- row with the greatest vintage <= D. vintage_known = 0 marks history backfilled from
-- latest-only APIs, whose released_at is an estimate (period end + the series' lag).
CREATE TABLE IF NOT EXISTS macro_series (
    id String,
    name String,
    unit LowCardinality(String),
    frequency LowCardinality(String),
    seasonal LowCardinality(String),
    source LowCardinality(String),
    source_series String,
    credit String,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY id;

CREATE TABLE IF NOT EXISTS macro_observations (
    series_id LowCardinality(String),
    period Date,
    vintage Date,
    value Float64,
    released_at DateTime,
    vintage_known UInt8,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (series_id, period, vintage);
