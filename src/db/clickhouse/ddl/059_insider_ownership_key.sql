-- insider_transactions' sort key gains ownership; accession is kept beside it.
--
-- The key was (symbol, txn_date, insider_name, code, price, shares), so a
-- director's direct and indirect purchases of the same size at the same price
-- were one row after a merge: ANT's Christopher Liddell bought 18,072 shares at
-- $83 directly and 18,072 more through a spouse, and only one was kept.
-- Ownership (D direct, I indirect) tells them apart. The accession is NOT in the
-- key: a 4/A restates the trades of the Form 4 it amends under another
-- accession, and with the accession in the key each amended trade would stand
-- twice. It is stored only to trace a row to its filing.
--
-- An in-place ALTER, so there is no copy, swap or staging table. Adding the
-- columns and widening the key in one statement is metadata only (the key may
-- gain columns added by the same ALTER), existing rows read '' for both, and it
-- is a no-op on a table that already has them, which ddl/003 creates for fresh
-- and rebuilt databases. No DEFAULT: ClickHouse refuses to put a column with a
-- default expression in the key in the same ALTER, and String's own default is ''.
--
-- Rows stored before this have ownership '' and accession ''. They are legacy:
-- clickhouse.supersede_insider deletes one once the same trade is stored with an
-- ownership.
ALTER TABLE insider_transactions
    ADD COLUMN IF NOT EXISTS ownership LowCardinality(String),
    ADD COLUMN IF NOT EXISTS accession String,
    MODIFY ORDER BY (symbol, txn_date, insider_name, code, price, shares, ownership);
