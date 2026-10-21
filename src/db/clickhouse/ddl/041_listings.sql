-- Companies that listed by IPO: the first final prospectus (424B4) a
-- registrant filed before any 10-K, 10-Q, 20-F or 40-F. Blank-check companies
-- and the companies that merged into them are not listings. Fair value treats
-- a company as newly listed for a year after ipo_date. See src/transform/listings.py.
CREATE TABLE IF NOT EXISTS listings (
    symbol       LowCardinality(String),
    cik          UInt64,
    ipo_date     Date,
    accession    String,
    primary_doc  String,
    as_of        Date,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(as_of)
ORDER BY symbol;
