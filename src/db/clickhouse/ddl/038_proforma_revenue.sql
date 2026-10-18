-- Pro forma revenue (ASC 805, BusinessAcquisitionsProFormaRevenue): what a
-- 10-K says revenue would have been had the businesses bought been owned all
-- along, for the year reported and the year before, BOTH FROM THE SAME FILING
-- (src/transform/proforma_revenue.py). Growth on the pair is like-for-like
-- growth for the acquisitions that filing covers. Keyed by issuer CIK: the
-- figure belongs to the company, not to one of its share classes.
CREATE TABLE IF NOT EXISTS proforma_revenue (
    symbol       LowCardinality(String),
    cik          UInt64,
    accession    String,
    filed        Date,
    fy_end       Date,
    pf_current   Float64,
    pf_prior     Float64,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (cik, fy_end, accession);
