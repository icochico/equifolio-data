-- Shares now per share in the filed count the valuation was struck on: a split
-- after the last filing, seen as an IEX overnight move by an exact split
-- ratio (src/transform/market_snapshot.py apply_pending_splits). 1 if none.
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS split_factor Float64 DEFAULT 1;
