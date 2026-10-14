-- An IEX overnight move by about a split ratio after the last filed share
-- count (src/transform/market_snapshot.py flag_pending_splits): the ratio, and
-- the row's market value and multiples are withheld until a filing settles
-- the count. 1 if none.
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS split_factor Float64 DEFAULT 1;
