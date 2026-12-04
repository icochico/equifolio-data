-- What each company's 10-K says of its customers and competitors, and the share
-- of employees who left in the year where it states one.
ALTER TABLE company_narrative ADD COLUMN IF NOT EXISTS customer_text String DEFAULT '' AFTER business_text;
ALTER TABLE company_narrative ADD COLUMN IF NOT EXISTS turnover Nullable(Float64) AFTER employees;
