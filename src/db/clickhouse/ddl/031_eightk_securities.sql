-- The dilution feed's inputs (transform/eightk_classify.py, questions 2026-10-09b):
-- which kind of new security a filing sells, and one line saying what it
-- announces, cut from the filing's own text. Filings citing Items 1.01, 2.03
-- or 3.02 are classified from this version on too: offerings are filed there.
ALTER TABLE eightk_classifications ADD COLUMN IF NOT EXISTS securities_kind LowCardinality(String) DEFAULT '';
ALTER TABLE eightk_classifications ADD COLUMN IF NOT EXISTS securities_confidence Float32 DEFAULT 0;
ALTER TABLE eightk_classifications ADD COLUMN IF NOT EXISTS headline String DEFAULT '';
