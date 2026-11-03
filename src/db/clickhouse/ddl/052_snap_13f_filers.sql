-- Serving snapshots: universe-wide intermediates the API used to rebuild from
-- the raw tables on every request. Each is a refreshable materialized view:
-- ClickHouse recomputes it in full every 15 minutes and swaps the result in
-- whole, so a reader sees the old snapshot or the new one, never a mix, and
-- answers lag a load by at most one refresh.
--
-- Each view refreshes at its own minute past the quarter hour (OFFSET), with
-- a minute of jitter either way (RANDOMIZE FOR), so the five never fire
-- together and none on the scheduler's :00/:30 starts (load:all 07:00,
-- compute:metrics 07:30, which already runs near the memory ceiling).
--
-- CREATE ... IF NOT EXISTS does not change an existing view: to change a
-- definition, add a migration that drops and recreates it.

-- Every (quarter, filer) pair with a 13F. /holder-changes compares only the
-- filers that reported both quarters; asked of institutional_holdings, whose
-- key starts with the symbol, that read the whole table twice per request
-- (DATA-P-03).
CREATE MATERIALIZED VIEW IF NOT EXISTS snap_13f_filers
REFRESH EVERY 15 MINUTE OFFSET 3 MINUTE RANDOMIZE FOR 2 MINUTE
ENGINE = MergeTree ORDER BY (period_end, holder_cik)
AS SELECT DISTINCT period_end, holder_cik FROM institutional_holdings;
