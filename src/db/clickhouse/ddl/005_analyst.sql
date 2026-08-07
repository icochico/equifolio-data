-- Analyst-firm "Leader" placements (Gartner, Forrester, Omdia, IDC, ISG,
-- KuppingerCole). Curated: no firm publishes an API, so rows are extracted from
-- documents vendors publish about themselves and every row keeps its source.
--
-- Only rows that cleared the review gate are loaded here; held rows stay in the
-- review partition so they are visible without being counted.
CREATE TABLE IF NOT EXISTS analyst_placements (
    symbol       LowCardinality(String),
    firm         LowCardinality(String),
    report_type  LowCardinality(String),
    category     String,
    category_raw String,
    year         UInt16,
    tier         LowCardinality(String),
    region       LowCardinality(String),
    -- Leader tier AND a ranked report: Peer Insights "Customers' Choice" is a
    -- review award, not a quadrant, and must never count.
    is_leader    UInt8,
    source_url   String,
    source_kind  LowCardinality(String),
    confidence   Float32,
    extracted_at DateTime,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
-- One row per (symbol, firm, category, year, region): the same award announced
-- on a hub and again on a blog is one placement, so a re-run replaces it.
ORDER BY (symbol, firm, category, year, region)
PARTITION BY year;
