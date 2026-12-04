-- Freely licensed photos of the people tied to each company, with their credit.
CREATE TABLE IF NOT EXISTS officer_photos (
    cik         UInt64,
    person      String,
    url         String,
    page        String,
    credit      String,
    license     LowCardinality(String),
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (cik, person);
