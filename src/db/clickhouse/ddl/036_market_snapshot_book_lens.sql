-- The book-value lens (src/transform/book_lens.py): tangible book per common
-- share (traded basis; ex-AOCI for life insurers), ROTE and its basis, the
-- cohort, the fitted P/TB and the cohort's residual spread that day.
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS tbvps_common Nullable(Float64);
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS rote Nullable(Float64);
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS rote_basis String DEFAULT '';
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS book_lens_cohort String DEFAULT '';
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS justified_ptb Nullable(Float64);
ALTER TABLE market_snapshot ADD COLUMN IF NOT EXISTS book_lens_resid_sd Nullable(Float64);
