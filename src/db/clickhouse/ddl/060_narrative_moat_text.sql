-- What each company's 10-K says keeps its rivals out, and what could let them in.
ALTER TABLE company_narrative ADD COLUMN IF NOT EXISTS moat_text String DEFAULT '' AFTER customer_text;
