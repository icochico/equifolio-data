-- audit_findings: one row per finding of the weekly accuracy audit
-- (src/audit/accuracy.py). Every finding is checked against the filer's own
-- figures before it is kept, so a count here is a defect of ours, not of the
-- filing. Kept a year so a defect class can be followed week to week. A plain
-- MergeTree, not a Replacing one: two findings may share every key column (an
-- annual and a quarterly row for one date), and a rerun of a day deletes that
-- day's rows before it writes.
CREATE TABLE IF NOT EXISTS audit_findings (
    run_date     Date,
    check_id     LowCardinality(String),
    field        LowCardinality(String),
    symbol       String,
    period_end   String,
    detail       String,
    ingested_at  DateTime DEFAULT now()
) ENGINE = MergeTree
ORDER BY (run_date, check_id, field, symbol, period_end)
TTL run_date + INTERVAL 1 YEAR;
