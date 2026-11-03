-- Two projections for the stock-to-funds direction of etf_holdings.
--
-- The table is ordered by fund, so "which funds hold this stock" (the ETF
-- exposure answer) scanned the ticker column of every row, and the newest
-- period of each of those funds re-read every period they ever filed. A
-- bloom-filter skip index does not help: a granule of fund-ordered rows holds
-- some line for nearly every ticker. Measured on 11.4M rows, the exposure
-- query read 163M rows in 585 ms before and 19M rows in 178 ms after.
--
-- A projection on a ReplacingMergeTree must say what a merge does to it;
-- `rebuild` recomputes it from the merged rows, so it never keeps a replaced
-- line. Projections only cover parts written after they exist; parts already
-- on disk get them from a one-off
--   ALTER TABLE etf_holdings MATERIALIZE PROJECTION by_ticker;
--   ALTER TABLE etf_holdings MATERIALIZE PROJECTION fund_latest;
-- which is not here because every migration pass re-runs this file.
ALTER TABLE etf_holdings MODIFY SETTING deduplicate_merge_projection_mode = 'rebuild';
ALTER TABLE etf_holdings ADD PROJECTION IF NOT EXISTS by_ticker
    (SELECT holding_ticker, fund_series_id, period_end ORDER BY holding_ticker, fund_series_id, period_end);
ALTER TABLE etf_holdings ADD PROJECTION IF NOT EXISTS fund_latest
    (SELECT fund_series_id, max(period_end) GROUP BY fund_series_id);
