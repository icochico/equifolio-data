-- Daily price analytics: RSI, realised volatility, 52-week position, momentum.
--
-- A SEPARATE table from `metric_values` for one reason, and it is a licensing
-- reason rather than a technical one.
--
-- `metric_values` is computed from `price_marks` — prices recovered from 13F and
-- N-PORT filings, which are public domain and may be resold. Everything in it is
-- therefore redistributable, and that property is what the paid tier rests on.
--
-- These metrics cannot be computed from those marks. There are 24 quarterly
-- price points; a 14-day RSI or a 30-day realised volatility needs daily bars,
-- which means `eod_bars` — vendor-scraped and display-use only. Writing them
-- into `metric_values` would mix redistributable and non-redistributable rows in
-- one table with no column to tell them apart, and the mixing is irreversible:
-- afterwards nobody can say which rows were safe to sell.
--
-- So they live here, the whole table is registered non-redistributable in
-- `api/licensing.py`, and `metric_values` stays unambiguously sellable.
--
-- `source` records the price relation each row was derived from, so if a
-- licensed feed is ever adopted the redistributable rows are identifiable
-- without recomputing the lot.
CREATE TABLE IF NOT EXISTS price_analytics (
    symbol      LowCardinality(String),
    metric      LowCardinality(String),
    dt          Date,
    period_type LowCardinality(String),
    value       Float64,
    --: The price relation behind the row: 'eod_bars' today. Present so a future
    --: licensed feed can be told apart from a scraped one row by row.
    source      LowCardinality(String) DEFAULT 'eod_bars',
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
PARTITION BY toYYYYMM(dt)
ORDER BY (symbol, metric, dt);
