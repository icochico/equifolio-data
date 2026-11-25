-- Revenue, EBITDA and free-cash-flow guidance, as each company filed it in the
-- earnings release furnished under Item 2.02 of an 8-K. Public domain, so
-- resellable, unlike analyst consensus.
--
-- One row per figure per filing: a company that guides the same year four
-- times leaves four rows, and the sequence is the revision history. Readers
-- take the newest filing per (metric, period_end) for "current guidance".
--
-- metric: revenue | revenue_growth | adjusted_ebitda | free_cash_flow.
-- unit 'usd' (low/high in dollars) or 'pct' (a growth rate, in percent).
-- A range stays a range, as filed; prior_low/prior_high are the range the
-- release says it replaces ("compared to the prior guidance range of ...").
-- evidence holds the words the figure was read from, numbers verbatim.
CREATE TABLE IF NOT EXISTS company_guidance (
    symbol          LowCardinality(String),
    cik             UInt64,
    accession       String,
    filed           Date,
    metric          LowCardinality(String),
    basis           LowCardinality(String),   -- '' or 'non-gaap'
    scope           LowCardinality(String),   -- 'quarter' | 'year'
    fiscal_year     UInt16,
    fiscal_quarter  UInt8,                    -- 0 for a year
    period_end      Date,                     -- fiscal period end: the month end, or a 52/53-week filer's own date
    unit            LowCardinality(String),
    low             Float64,
    high            Float64,
    prior_low       Nullable(Float64),
    prior_high      Nullable(Float64),
    evidence        String,
    url             String,
    ingested_at     DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
-- scope is in the key: a December filer's fourth quarter and its year both end
-- on 31 December (scripts/rekey_company_guidance.py rebuilds an older table).
ORDER BY (symbol, metric, basis, scope, period_end, filed, accession);
