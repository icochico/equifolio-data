-- Serving snapshots for the Discovery feeds (DATA-P-04; see 052 for how a
-- snapshot refreshes). Every /v1/discover/* feed rebuilt these from the raw
-- tables on each request: two passes over 800 days of 13F holdings, every
-- company profile, and every market cap ever computed.

-- How many 13F managers hold each stock, in the two newest settled quarters.
-- A quarter's filings arrive over 45+ days, so the newest quarter present is
-- a thin slice of early filers; one holding at least half the filers of the
-- busiest recent quarter is settled (see queries.holders for the long
-- version). The settled quarters are the ones this snapshot holds.
CREATE MATERIALIZED VIEW IF NOT EXISTS snap_13f_holder_counts
REFRESH EVERY 15 MINUTE OFFSET 5 MINUTE RANDOMIZE FOR 2 MINUTE
ENGINE = MergeTree ORDER BY (symbol, period_end)
AS WITH
    q AS (SELECT period_end, uniqExact(holder_cik) AS filers
          FROM institutional_holdings WHERE period_end >= today() - 800
          GROUP BY period_end),
    settled AS (SELECT period_end FROM q
          WHERE filers >= (SELECT max(filers) FROM q) / 2
          ORDER BY period_end DESC LIMIT 2)
SELECT symbol, period_end, uniqExact(holder_cik) AS n
FROM institutional_holdings
WHERE period_end IN (SELECT period_end FROM settled) AND symbol != ''
GROUP BY symbol, period_end;

-- One primary listing per CIK: the ticker the most 13F managers hold in the
-- newest settled quarter, which is always the common stock (ties go to a
-- ticker without a class suffix, then the shorter one). See discover.py.
CREATE MATERIALIZED VIEW IF NOT EXISTS snap_listing
REFRESH EVERY 15 MINUTE OFFSET 7 MINUTE RANDOMIZE FOR 2 MINUTE
ENGINE = MergeTree ORDER BY cik
AS WITH
    q AS (SELECT period_end, uniqExact(holder_cik) AS filers
          FROM institutional_holdings WHERE period_end >= today() - 800
          GROUP BY period_end),
    settled AS (SELECT period_end FROM q
          WHERE filers >= (SELECT max(filers) FROM q) / 2
          ORDER BY period_end DESC LIMIT 2),
    held AS (SELECT symbol, uniqExact(holder_cik) AS n FROM institutional_holdings
          WHERE period_end = (SELECT max(period_end) FROM settled) GROUP BY symbol),
    profiles AS (SELECT cik, symbol, any(name) AS name, any(sector) AS sector
          FROM company_profiles FINAL WHERE symbol != '' GROUP BY cik, symbol)
SELECT p.cik AS cik,
       argMax(p.symbol, (h.n, position(p.symbol, '-') = 0, -length(p.symbol))) AS symbol,
       argMax(p.name, h.n) AS name, argMax(p.sector, h.n) AS sector
FROM profiles AS p LEFT JOIN held AS h ON h.symbol = p.symbol GROUP BY p.cik;

-- Each symbol's latest market cap (shares outstanding x the SEC-derived
-- price) and the date it was computed for: a company whose cap stopped being
-- recomputed has stopped filing.
CREATE MATERIALIZED VIEW IF NOT EXISTS snap_market_cap
REFRESH EVERY 15 MINUTE OFFSET 9 MINUTE RANDOMIZE FOR 2 MINUTE
ENGINE = MergeTree ORDER BY symbol
AS SELECT symbol, argMax(value, dt) AS mcap, max(dt) AS last_dt
FROM metric_values WHERE metric = 'market_cap' GROUP BY symbol;
