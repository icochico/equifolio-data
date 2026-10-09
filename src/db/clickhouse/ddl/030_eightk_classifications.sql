-- What each catch-all 8-K is about, as judged by TypeSafe's Jev
-- (src/transform/eightk_classify.py).
--
-- Only filings cited solely under Item 8.01 "Other Events" or 7.01
-- "Regulation FD Disclosure": the item titles of every other 8-K already say
-- what happened. One row per filing (accession), under its common-stock ticker.
--
-- These are a model's judgments, not facts read from the filing, and are
-- stored with their probabilities so a reader can choose its own threshold:
-- on 298 hand-labelled filings the event type was right 98% of the time at
-- event_confidence >= 0.95 and 80% between 0.5 and 0.8. `questions` names the
-- version of the questions asked; a change of taxonomy is a new version, and
-- ReplacingMergeTree keeps the newest classification of a filing.
CREATE TABLE IF NOT EXISTS eightk_classifications (
    accession                  String,
    symbol                     LowCardinality(String),
    cik                        UInt64,
    filed                      Date,
    event_type                 LowCardinality(String),
    event_confidence           Float32,
    event_probabilities        String,    -- JSON {type: probability}, types >= 1% only
    has_guidance               Float32,   -- P(the filing states a financial outlook)
    issues_securities          Float32,   -- P(it sells or sets up a sale of new securities)
    price_relevance            Float32,   -- 0 administrative .. 4 major event
    price_relevance_confidence Float32,
    model                      LowCardinality(String),
    questions                  LowCardinality(String),
    ingested_at                DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY accession;
