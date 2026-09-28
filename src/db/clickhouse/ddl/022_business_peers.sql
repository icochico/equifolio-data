-- Companies in the same business, by the words of their filed descriptions
-- (TF-IDF cosine over Item 1 of the 10-K, or the prospectus summary for a
-- company that has not filed one). Recomputed weekly; readers take each
-- symbol's newest run. See src/transform/business_peers.py.
CREATE TABLE IF NOT EXISTS business_peers (
    symbol      LowCardinality(String),
    peer        LowCardinality(String),
    similarity  Float64,
    computed_at DateTime,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (symbol, peer);
