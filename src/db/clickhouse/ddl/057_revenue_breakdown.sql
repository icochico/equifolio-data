-- Every revenue figure a periodic report splits by segment, product, region or
-- large customer, as tagged, with the company total it splits. Which parts make
-- a whole is decided when read: see src/transform/revenue_breakdown.py.
CREATE TABLE IF NOT EXISTS revenue_breakdown (
    cik          UInt64,
    accession    String,
    form         LowCardinality(String),
    filed        Date,
    kind         LowCardinality(String),
    member       String,
    label        String,
    parent       String,
    scope        LowCardinality(String),
    value        Float64,
    tag          LowCardinality(String),
    period_start Date,
    period_end   Date,
    months       UInt8,
    currency     LowCardinality(String),
    step         Float64,
    -- Place in the filing: a subtotal stands beside its parts.
    seq          UInt32,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (cik, accession, seq);
