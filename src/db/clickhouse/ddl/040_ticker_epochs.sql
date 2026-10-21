-- Tickers whose current security began after another's under the same
-- symbol (SPCX: the Tuttle SPAC ETF until April 2026, SpaceX from June), read
-- from the issuer part of the CUSIPs in the SEC fails-to-deliver file. Prices
-- keyed by ticker alone are read from `since`. See src/transform/ticker_epochs.py.
CREATE TABLE IF NOT EXISTS ticker_epochs (
    symbol       LowCardinality(String),
    since        Date,
    issuer       String,
    prior_issuer String,
    as_of        Date,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(as_of)
ORDER BY symbol;
