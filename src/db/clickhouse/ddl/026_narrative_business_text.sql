-- A longer stretch of the business section, for matching companies to peers.
--
-- `description` is trimmed to ~1,400 characters to be read, and a filing whose
-- opening is a pitch rather than a product list says nothing matchable in that
-- space: Cerebras' first 1,400 characters are "speed unlocks value" and never
-- say chips or systems, so its closest descriptions were DigitalOcean and Joby.
-- Empty where the row predates this column; readers fall back to `description`.
ALTER TABLE company_narrative ADD COLUMN IF NOT EXISTS business_text String DEFAULT '' AFTER description;
