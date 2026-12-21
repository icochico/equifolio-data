-- Document frequency of every term in the business descriptions behind the
-- latest business_peers run: df is the number of usable descriptions holding
-- the term, docs how many were usable. With them any two descriptions can be
-- scored on the same TF-IDF weights (business_peers.pair_similarity), not only
-- the top matches business_peers keeps. Readers take the newest computed_at.
CREATE TABLE IF NOT EXISTS description_terms (
    term        String,
    df          UInt32,
    docs        UInt32,
    computed_at DateTime,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY term;
