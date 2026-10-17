-- The listed companies each company names as competitors in its newest
-- annual report (sentences about competing, in the 10-K's own words; see
-- src/transform/named_competitors.py). Keyed by issuer CIK, since a name
-- matches the company, not one of its share classes. Recomputed weekly;
-- readers take the newest run.
CREATE TABLE IF NOT EXISTS named_competitors (
    cik            UInt64,
    competitor_cik UInt64,
    mentions       UInt32,
    accession      String,
    filed          Date,
    computed_at    DateTime,
    ingested_at    DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(computed_at)
ORDER BY (cik, competitor_cik);
