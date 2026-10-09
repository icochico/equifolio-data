-- Daily bars built from IEX's free historical feed (src/ingest/iex_hist.py).
--
-- Why a table of its own rather than rows in eod_bars:
--   * eod_bars is keyed (symbol, dt) with no source in the key, so an IEX bar
--     for the same stock and day REPLACES the vendor bar on merge — loading
--     one IEX session hid 5,400 Yahoo closes under FINAL. The two are not the
--     same measurement: IEX's close is its last round-lot trade on one
--     exchange, the vendor close is the consolidated official close.
--   * IEX's terms permit redistribution with attribution; the vendor bars do
--     not. As with price_marks, keeping them apart lets the serving layer
--     answer "may this customer receive it" per table, not per row.
--
-- Prices are as traded (never split-adjusted); adj_close equals close.
CREATE TABLE IF NOT EXISTS eod_bars_iex (
    symbol       LowCardinality(String),
    dt           Date,
    open Float64, high Float64, low Float64, close Float64,
    volume       UInt64,
    adj_close    Float64,
    source       LowCardinality(String) DEFAULT 'iex',
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, dt)
PARTITION BY toYYYYMM(dt);
