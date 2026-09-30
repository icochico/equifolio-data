-- Acquisitions and disposals, from the 8-Ks that announce (Item 1.01, or 3.02
-- when the shares are the news) and complete (Item 2.01) them. Public domain.
--
-- One row per filing and ticker: an announcement and its completion are two
-- rows, which is how a reader tells a pending deal from a closed one.
-- role: acquirer | target | seller — the filer's side.
-- consideration: the headline value as the filing states it, in dollars, with
-- consideration_basis naming it ("implied equity value", "total purchase
-- price"). cash and contingent (milestones, earn-outs) are kept apart;
-- shares_issued when a completion counts them; per_share when the filer is
-- the target and a price per share is stated. form: cash | stock | mixed | ''.
CREATE TABLE IF NOT EXISTS corporate_deals (
    symbol               LowCardinality(String),
    cik                  UInt64,
    accession            String,
    filed                Date,
    item                 LowCardinality(String),
    status               LowCardinality(String),
    role                 LowCardinality(String),
    counterparty         String,
    agreement            String,
    consideration        Nullable(Float64),
    consideration_basis  String,
    cash                 Nullable(Float64),
    contingent           Nullable(Float64),
    shares_issued        Nullable(Float64),
    per_share            Nullable(Float64),
    form                 LowCardinality(String),
    evidence             String,
    url                  String,
    ingested_at          DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, filed, accession);
