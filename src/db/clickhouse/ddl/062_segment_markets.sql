-- Each company's revenue labels (product or segment split of its newest
-- annual filing) mapped onto the shared market list in
-- metrics/config/markets.yaml; see src/transform/segment_markets.py. Keyed by
-- issuer CIK. source is llm (proposed and checked) or override (hand-set in
-- metrics/config/market_overrides.yaml). Readers take the newest row.
CREATE TABLE IF NOT EXISTS segment_markets (
    cik         UInt64,
    label       String,
    kind        LowCardinality(String),
    market      LowCardinality(String),
    source      LowCardinality(String),
    computed_at DateTime,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (cik, kind, label);
