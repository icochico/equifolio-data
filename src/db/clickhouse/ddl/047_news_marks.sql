-- news_marks: when a news job last completed a read it vouches for. The live
-- filings poll records "filings_live" after it has read EDGAR's current 8-K
-- feed and stored every new covered 8-K on it; why-it-moved (src/news/moves.py)
-- writes "nothing in our sources explains" only when that mark is after the
-- session's close. ReplacingMergeTree(at): one row per name, the latest kept.
CREATE TABLE IF NOT EXISTS news_marks (
    name         LowCardinality(String),
    at           DateTime,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(at)
ORDER BY name;
