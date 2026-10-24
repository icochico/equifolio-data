-- Text is written on request, never by a job. Each stored text carries the model
-- name the app sent and when it was written; a job row has model '' and no time.
-- news_why.candidates: the ids of the items in the window the on-request why may cite.
ALTER TABLE news_why ADD COLUMN IF NOT EXISTS candidates Array(String);
ALTER TABLE news_why ADD COLUMN IF NOT EXISTS model String DEFAULT '';
ALTER TABLE news_why ADD COLUMN IF NOT EXISTS written_at Nullable(DateTime);
ALTER TABLE news_items ADD COLUMN IF NOT EXISTS summary_model String DEFAULT '';
ALTER TABLE news_items ADD COLUMN IF NOT EXISTS summary_at Nullable(DateTime);
ALTER TABLE news_earnings_comment ADD COLUMN IF NOT EXISTS model String DEFAULT '';
ALTER TABLE news_earnings_comment ADD COLUMN IF NOT EXISTS written_at Nullable(DateTime);
