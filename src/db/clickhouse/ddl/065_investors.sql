-- Top Investors: each 13F filer's portfolio, quarter by quarter, and what it
-- returned; and the trades US officials disclose under the STOCK Act.

-- Every manager's reported long positions, by manager. The same filings as
-- `institutional_holdings`, which is ordered by stock and starts in June 2025;
-- a portfolio is read by its owner and needs five years. One partition a
-- quarter, replaced whole, so a restatement leaves nothing behind.
CREATE TABLE IF NOT EXISTS investor_positions (
    holder_cik   UInt64,
    period_end   Date,
    cusip        FixedString(9),
    symbol       LowCardinality(String),
    issuer       LowCardinality(String),
    shares       Float64,
    value        Float64,
    filed        Date,
    holder_name  LowCardinality(String)
) ENGINE = MergeTree
PARTITION BY period_end
ORDER BY (holder_cik, cusip);

-- What each security did from one quarter's end to the next, by the filers' own
-- valuations, and whether market prices agree.
CREATE TABLE IF NOT EXISTS investor_securities (
    period_end  Date,
    cusip       FixedString(9),
    symbol      LowCardinality(String),
    px          Float64,          -- median value / shares over the filers
    filers      UInt32,
    split       Float64,          -- shares after / shares before, to the next quarter
    move        Float64,          -- value after / value before of a position left alone; 0: not known
    basis       LowCardinality(String)  -- market, filings, quote and gone (no longer reported: still trading, or not), open (the newest quarter)
) ENGINE = MergeTree
PARTITION BY period_end
ORDER BY cusip;

-- The chained portfolio, 100 at its first date. `held`: from each quarter's
-- end, as the manager held it. `copied`: from the filing deadline, as a reader
-- of the filings could have.
CREATE TABLE IF NOT EXISTS investor_curve (
    holder_cik  UInt64,
    dt          Date,
    held        Float64,
    copied      Nullable(Float64)
) ENGINE = MergeTree
ORDER BY (holder_cik, dt);

CREATE TABLE IF NOT EXISTS investor_summary (
    holder_cik     UInt64,
    name           String,
    period_end     Date,
    prior_period   Nullable(Date),
    filed          Date,
    value          Float64,
    value_prior    Nullable(Float64),
    positions      UInt32,
    top10_pct      Float64,
    turnover_pct   Nullable(Float64),
    new_count      UInt32,
    added_count    UInt32,
    trimmed_count  UInt32,
    sold_count     UInt32,
    first_period   Date,
    quarters       UInt32,
    min_positions  UInt32,        -- fewest over the last year's quarters
    covered        Float64,
    ret_ytd        Nullable(Float64),
    ret_1y         Nullable(Float64),
    ret_3y         Nullable(Float64),
    ret_5y         Nullable(Float64),
    copied_1y      Nullable(Float64),
    copied_3y      Nullable(Float64),
    copied_5y      Nullable(Float64),
    drawdown       Nullable(Float64),   -- worst fall over the last 3 years, month ends
    top            Array(Tuple(String, String, Float64)),
    as_of          Date,
    computed_at    DateTime
) ENGINE = MergeTree
ORDER BY holder_cik;

-- What officials disclose: House members (Clerk of the House) and the President
-- (Office of Government Ethics). Amounts are ranges by law, never exact.
-- By law these reports may not be used for a commercial purpose, news media
-- aside (5 U.S.C. 13107(c)): see docs/sources.md.
CREATE TABLE IF NOT EXISTS official_filings (
    official    LowCardinality(String),   -- slug in src/investors/roster.yaml
    doc_id      String,
    kind        LowCardinality(String),   -- trades, annual
    filed       Date,
    as_of       Date,                     -- annual: the year's end; trades: = filed
    url         String,
    rows_read   UInt32,
    rows_unread UInt32,                   -- rows seen but not certain enough to use
    readable    Bool,                     -- false: a paper form without text
    updated_at  DateTime
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (official, doc_id);

CREATE TABLE IF NOT EXISTS official_trades (
    official    LowCardinality(String),
    doc_id      String,
    line        UInt32,
    symbol      LowCardinality(String),
    asset       String,
    kind        LowCardinality(String),   -- stock, fund, option, bond, other
    side        LowCardinality(String),   -- buy, sell, sell_partial, exchange
    traded      Date,
    filed       Date,
    low         Float64,
    high        Nullable(Float64),        -- null: more than `low`, no upper end given
    owner       LowCardinality(String),
    status      LowCardinality(String),   -- the House's: new, amended, deleted
    updated_at  DateTime
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (official, doc_id, line);

CREATE TABLE IF NOT EXISTS official_holdings (
    official    LowCardinality(String),
    doc_id      String,
    line        UInt32,
    symbol      LowCardinality(String),
    asset       String,
    kind        LowCardinality(String),
    as_of       Date,
    low         Float64,
    high        Nullable(Float64),
    shares      Nullable(Float64),        -- the rare report that says
    owner       LowCardinality(String),
    updated_at  DateTime
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY (official, doc_id, line);

-- The portfolio those two add up to today. An estimate: the last yearly report,
-- then every trade since, each range taken at its middle.
CREATE TABLE IF NOT EXISTS official_positions (
    official    LowCardinality(String),
    symbol      LowCardinality(String),
    asset       String,
    kind        LowCardinality(String),
    start_as_of Nullable(Date),           -- the yearly report it starts from; null: trades only
    shares      Float64,
    value       Float64,
    value_low   Float64,
    value_high  Float64,
    last_trade  Nullable(Date),
    as_of       Date,
    computed_at DateTime
) ENGINE = MergeTree
ORDER BY (official, symbol);

CREATE TABLE IF NOT EXISTS official_summary (
    official      LowCardinality(String),
    value         Float64,
    value_low     Float64,
    value_high    Float64,
    positions     UInt32,
    start_as_of   Nullable(Date),
    buys_12m      UInt32,
    sells_12m     UInt32,
    -- How the last year's stock purchases have done since, each against the
    -- S&P 500 over the same days: the middle one, and the share ahead of it.
    buys_priced   UInt32,
    buys_return   Nullable(Float64),
    buys_market   Nullable(Float64),      -- the S&P 500 over the same days, the middle one
    buys_excess   Nullable(Float64),
    buys_beat_pct Nullable(Float64),
    last_trade    Nullable(Date),
    last_filed    Nullable(Date),
    rows_unread   UInt32,
    unreadable    UInt32,
    top           Array(Tuple(String, String, Float64)),
    as_of         Date,
    computed_at   DateTime
) ENGINE = MergeTree
ORDER BY official;

-- Who the person behind a portfolio is: a free photo and how often their
-- Wikipedia article was read.
CREATE TABLE IF NOT EXISTS investor_people (
    slug        String,
    photo_url   String,
    photo_page  String,
    photo_credit String,
    photo_license String,
    views_90d   UInt64,
    updated_at  DateTime
) ENGINE = ReplacingMergeTree(updated_at)
ORDER BY slug;
