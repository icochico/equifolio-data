-- The staging table for insider_transactions' new sort key.
--
-- insider_transactions was keyed (symbol, txn_date, insider_name, code, price,
-- shares), so a director's direct and indirect purchases of the same size at the
-- same price were one row. A sort key cannot be altered, so the table is rebuilt:
-- this file only creates the empty twin, which is harmless to apply at any time
-- and on every start. Nothing is copied or swapped here, because a copy that ran
-- on each start would repeat, and a rename that ran half-way would leave the
-- serving table missing. scripts/migrate_insider_key.py copies the rows, checks
-- the count and swaps the two, keeping the old table as
-- insider_transactions__old_<date>.
--
-- After the swap the next start creates an empty insider_transactions_v2 again;
-- it is unused and may be dropped.
CREATE TABLE IF NOT EXISTS insider_transactions_v2 (
    symbol LowCardinality(String), insider_name String,
    insider_role LowCardinality(String),
    txn_date Date, code LowCardinality(String),
    shares Float64, price Float64, value Float64,
    filed Date, ingested_at DateTime DEFAULT now(),
    ownership LowCardinality(String) DEFAULT '',
    accession String DEFAULT ''
) ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY (symbol, txn_date, insider_name, code, price, shares, ownership, accession);
