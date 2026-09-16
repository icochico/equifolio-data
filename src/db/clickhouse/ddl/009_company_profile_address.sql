-- Address and registration detail from the same submissions document the rest
-- of company_profiles comes from. Added rather than folded into 006 because
-- CREATE TABLE IF NOT EXISTS cannot widen a table that already exists, and
-- ADD COLUMN IF NOT EXISTS is safe to re-run on every migration pass.
--
-- The dashboard buys "headquarters" from a vendor. Every registrant states its
-- business address on the cover page of every filing, and the SEC serves it
-- structured.
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS hq_city String;
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS hq_state String;
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS hq_street String;
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS hq_zip String;
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS phone String;
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS state_of_incorporation String;
ALTER TABLE company_profiles ADD COLUMN IF NOT EXISTS entity_type String;
