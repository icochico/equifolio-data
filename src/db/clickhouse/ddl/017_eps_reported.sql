-- EPS as the company reported it in its own earnings release, on both bases.
--
-- The adjusted figure is what the market quotes and what a consensus estimate
-- is struck against — ServiceNow's June 2026 quarter is $0.29 under GAAP and
-- $0.90 adjusted — and taking it from the release rather than from a vendor
-- makes it filings-derived, and so redistributable like everything else here.
--
-- Both bases are kept. The GAAP row is not redundant: it is the gate. A
-- release whose GAAP EPS does not reconcile with the XBRL figure for the same
-- quarter has been read wrong — wrong column, wrong period, wrong scale — and
-- its adjusted figure is refused with it.
CREATE TABLE IF NOT EXISTS eps_reported (
    symbol       LowCardinality(String),
    filed        Date,
    accession    String,
    basis        LowCardinality(String),
    eps          Float64,
    evidence     String,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, filed, basis);
