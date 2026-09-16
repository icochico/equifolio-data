-- Business description and headcount extracted from the 10-K.
--
-- The only table in this pipeline whose contents come from prose rather than a
-- tagged field: neither Item 1 nor the human-capital headcount is in XBRL, and
-- dei:EntityNumberOfEmployees does not exist. Kept apart from company_profiles
-- because the provenance differs -- everything there is a structured field from
-- the submissions API, everything here is a regex over a filing -- and a reader
-- should be able to tell which is which.
CREATE TABLE IF NOT EXISTS company_narrative (
    symbol      LowCardinality(String),
    cik         UInt64,
    description String,
    employees   Nullable(UInt32),   -- absent when the filing states no total
    accession   String,             -- the 10-K it was read from
    filed       Date,
    fetched_at  DateTime,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol);
