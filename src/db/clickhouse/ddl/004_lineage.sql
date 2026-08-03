-- Provenance: keep the source us-gaap tag each standardized fact came from, so a
-- served metric can be traced back to the exact XBRL element in the filing
-- (the /v1/explain endpoint). Normalization already captures it; this persists it.
ALTER TABLE financials_std ADD COLUMN IF NOT EXISTS tag LowCardinality(String);
