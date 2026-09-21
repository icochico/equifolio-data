-- EPS guidance, as the company itself published it in an earnings release.
--
-- The resellable answer to "what was expected": analyst consensus belongs to
-- the vendor that compiles it and appears in no filing, but a company's own
-- outlook is filed under Item 2.02 like anything else.
--
-- A range stays a range. Collapsing "$1.20 to $1.30" to a midpoint throws away
-- the company's own statement of its uncertainty; the midpoint is taken on
-- read, from both ends as filed.
--
-- basis: 'gaap' or 'non-gaap', never merged — the adjusted figure excludes
-- what the company chose to exclude, and the two are not interchangeable.
-- scope: 'quarter' or 'year'. evidence keeps the sentence it was read from.
CREATE TABLE IF NOT EXISTS eps_guidance (
    symbol       LowCardinality(String),
    filed        Date,
    accession    String,
    scope        LowCardinality(String),
    basis        LowCardinality(String),
    eps_low      Float64,
    eps_high     Float64,
    evidence     String,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, filed, scope, basis);
