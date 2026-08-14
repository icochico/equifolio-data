-- Company profile from SEC submissions: sector, industry, exchange, FY end.
-- ReplacingMergeTree on fetched_at so a re-run corrects a reclassification
-- rather than adding a second row for the same company.
CREATE TABLE IF NOT EXISTS company_profiles
(
    symbol          LowCardinality(String),
    cik             UInt32,
    name            String,
    sic             LowCardinality(String),
    industry        String,
    sector          LowCardinality(String),
    exchange        LowCardinality(String),
    fiscal_year_end LowCardinality(String),
    fetched_at      DateTime,
    ingested_at     DateTime DEFAULT now()
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol);
