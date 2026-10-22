-- The resellable news feed (src/news/). Every served column is either an
-- official-source fact (SEC, BLS, BEA, Fed, Treasury) or text we generated from
-- such facts; publisher headlines, snippets and bodies are never stored here.
--
-- news_items: one row per feed item. `links` is JSON [{url, domain, at}],
-- `meta` JSON (figures, status). `author` is sec | template | model.
CREATE TABLE IF NOT EXISTS news_items (
    id           String,
    kind         LowCardinality(String),
    symbols      Array(String),
    occurred_at  DateTime,
    title        String,
    summary      String,
    source       LowCardinality(String),
    links        String,
    importance   UInt8,
    author       LowCardinality(String),
    meta         String,
    ingested_at  DateTime DEFAULT now(),
    INDEX symbols_bf symbols TYPE bloom_filter GRANULARITY 4
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY id;

-- news_why: the "why did it move" explanation for one symbol-session.
-- `sentences` is JSON [{text, cites}]; `cited_items` the news_items ids cited.
CREATE TABLE IF NOT EXISTS news_why (
    symbol       String,
    session      Date,
    ret          Float64,
    sigma60      Float64,
    spx_ret      Float64,
    peer_ret     Nullable(Float64),
    peers_n      UInt16,
    large        UInt8,
    explained    UInt8,
    sentences    String,
    cited_items  Array(String),
    price_source LowCardinality(String),
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, session);

-- news_earnings_comment: the generated comment on one earnings release.
CREATE TABLE IF NOT EXISTS news_earnings_comment (
    symbol       String,
    period_end   Date,
    filed        Date,
    text         String,
    figures      String,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, period_end);

-- news_rejections: model output the validators refused, kept for review.
CREATE TABLE IF NOT EXISTS news_rejections (
    task     LowCardinality(String),
    subject  String,
    reasons  Array(String),
    raw      String,
    at       DateTime DEFAULT now()
) ENGINE = MergeTree
ORDER BY (task, at);

-- news_gdelt_progress: the 15-minute GDELT slots already ingested.
CREATE TABLE IF NOT EXISTS news_gdelt_progress (
    slot         DateTime,
    files        UInt8,
    ingested_at  DateTime DEFAULT now()
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY slot;
