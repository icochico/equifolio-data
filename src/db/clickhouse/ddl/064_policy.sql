-- Laws, rules and presidential actions that may change what companies can
-- sell; see src/ingest/policy.py. The stage and dates are the official
-- record's. mechanism to quote are a model's reading of the text, used only
-- when status is 'live' (every check passed). status: new, skipped (screened out),
-- rejected (a check failed), queued (to be read), live.
CREATE TABLE IF NOT EXISTS policy_events (
    id             String,
    source         LowCardinality(String),
    title          String,
    url            String,
    published      Date,
    stage          LowCardinality(String),
    stage_date     Date,
    effective_date Nullable(Date),
    -- Days from enactment to the start, for a law that counts from it.
    delay_days     Int32,
    text_key       String,
    text_url       String,
    -- The text the reading is of; another text_key means a reread is due.
    read_key       String,
    tries          UInt8,
    status         LowCardinality(String),
    mechanism      LowCardinality(String),
    direction      LowCardinality(String),
    novelty        LowCardinality(String),
    countries      Array(String),
    markets        Array(String),
    summary        String,
    quote          String,
    note           String,
    model          LowCardinality(String),
    updated_at     DateTime64(3)
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY id;

-- What each event means for one exposed company, read from its own latest
-- periodic report. band: none, small, some, most, all of its sales in the
-- event's country, or unknown. stated_pct: percent of total revenue the
-- company itself puts on it. basis names the (events, filing) pair read.
CREATE TABLE IF NOT EXISTS policy_impacts (
    cik           UInt64,
    event_id      String,
    country       LowCardinality(String),
    share         Float64,
    band          LowCardinality(String),
    stated_pct    Nullable(Float64),
    excluded      Bool,
    quote         String,
    reason        String,
    filing        String,
    filing_url    String,
    period_end    Date,
    basis         String,
    model         LowCardinality(String),
    updated_at    DateTime64(3)
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (cik, event_id);

-- Geopolitical risk by country and month: the share of articles in ten
-- newspapers on geopolitical tension that name the country. Caldara, Dario
-- and Matteo Iacoviello (2022), "Measuring Geopolitical Risk", American
-- Economic Review 112(4), matteoiacoviello.com/gpr.htm. Context only.
CREATE TABLE IF NOT EXISTS country_risk (
    country     LowCardinality(String),
    month       Date,
    value       Float64,
    percentile  Float64,
    updated_at  DateTime
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (country, month);

-- Verdicts of the audit behind "Analyze with AI", by the exact question asked
-- (item, value and filings read; `src/audit/displayed.py`), so that no one pays
-- twice for one answer.
CREATE TABLE IF NOT EXISTS ai_answers (
    symbol    LowCardinality(String),
    key       FixedString(32),
    model     LowCardinality(String),
    answer    String,
    asked_at  DateTime64(3)
) ENGINE = ReplacingMergeTree(asked_at)
ORDER BY (symbol, key);
