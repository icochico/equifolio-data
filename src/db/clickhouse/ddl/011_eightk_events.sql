-- Material events from Form 8-K.
--
-- Not a news feed and not a replacement for one: this is the set of events a
-- company was legally obliged to announce, described in the SEC's own words.
-- For a filings-derived product that is the honest analogue, and unlike a
-- newswire it carries no licence.
--
-- One row per filing, not per item: an 8-K is a single event that may cite
-- several triggers, and splitting it would show the same announcement twice.
CREATE TABLE IF NOT EXISTS eightk_events (
    symbol      LowCardinality(String),
    cik         UInt64,
    company     String,
    accession   String,
    filed       Date,
    period      Nullable(Date),     -- the date of the event, which can precede filing
    accepted_at Nullable(DateTime), -- when EDGAR accepted it, to the second
    items       String,             -- the triggering items, in the SEC's wording
    url         String,
    fetched_at  DateTime,
    ingested_at DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, filed, accession);
