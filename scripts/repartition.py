"""Rebuild financials_std and metric_values without monthly partitions.

Both were partitioned by month of the period (financials_std by period_end,
metric_values by dt). Every read is per symbol across all of a company's
history, so each one probed every partition: financials_std held 400
partitions in 838 parts for 110 MB, and a single company's income statement
took 0.1-0.4 s of ClickHouse time. The fair-value batch makes eight such reads
per company, and at three companies at a time the server sat at ~1,000% CPU.

Each table is copied, a year of periods at a time so the insert stays well
under the memory limit, into a new table with the same columns, sort key and
ReplacingMergeTree version column and no partition key; the row count is
checked; the two are swapped atomically; and the old table is kept as
`<table>__old_<date>`. Nothing is dropped. A table already without a partition
key is skipped, so the script is safe to run again.

Run when nothing writes to the two tables (the scheduler's load and compute
jobs): it refuses to swap if the source's row count moved during the copy.

    python scripts/repartition.py [TABLE ...]
"""
from __future__ import annotations

import os
import sys
from datetime import date

import clickhouse_connect

TABLES = {"financials_std": "period_end", "metric_values": "dt"}
COPY_SETTINGS = {"max_insert_threads": 1, "max_threads": 4,
                 "max_partitions_per_insert_block": 100_000}


def unpartitioned_ddl(create: str, table: str, new: str) -> str:
    """The table's CREATE statement under a new name with no PARTITION BY."""
    lines = [ln for ln in create.splitlines() if not ln.strip().startswith("PARTITION BY")]
    out = "\n".join(lines)
    head, rest = out.split("\n", 1)
    if not head.rstrip().endswith(f".{table}") and not head.rstrip().endswith(f" {table}"):
        raise ValueError(f"unexpected CREATE header for {table}: {head!r}")
    return head.rsplit(table, 1)[0] + new + "\n" + rest


def repartition(ch, table: str, col: str) -> None:
    create = ch.query(f"SHOW CREATE TABLE {table}").result_rows[0][0]
    if "PARTITION BY" not in create:
        print(f"[{table}] already unpartitioned; nothing to do", flush=True)
        return
    new, old = f"{table}__repart", f"{table}__old_{date.today():%Y%m%d}"
    ch.command(f"DROP TABLE IF EXISTS {new}")
    ch.command(unpartitioned_ddl(create, table, new))
    before = ch.query(f"SELECT count() FROM {table}").result_rows[0][0]
    years = [y for (y,) in ch.query(
        f"SELECT DISTINCT toYear({col}) AS y FROM {table} ORDER BY y").result_rows]
    print(f"[{table}] copying {before:,} rows over {len(years)} years into {new}", flush=True)
    for y in years:
        ch.command(f"INSERT INTO {new} SELECT * FROM {table} WHERE toYear({col}) = {y}",
                   settings=COPY_SETTINGS)
    after_src = ch.query(f"SELECT count() FROM {table}").result_rows[0][0]
    if after_src != before:
        ch.command(f"DROP TABLE {new}")
        raise SystemExit(f"[{table}] source moved from {before:,} to {after_src:,} rows: something "
                         f"wrote during the copy. Nothing swapped.")
    # Compared deduplicated: the old table holds row versions in parts not yet
    # merged, which the fresh table's merges drop as it fills, so raw counts
    # differ by those duplicates (20,263 in financials_std) with nothing lost.
    src_final = ch.query(f"SELECT count() FROM {table} FINAL").result_rows[0][0]
    copied = ch.query(f"SELECT count() FROM {new} FINAL").result_rows[0][0]
    if copied != src_final:
        ch.command(f"DROP TABLE {new}")
        raise SystemExit(f"[{table}] the copy holds {copied:,} distinct rows against "
                         f"{src_final:,}. Nothing swapped.")
    ch.command(f"EXCHANGE TABLES {table} AND {new}")
    ch.command(f"RENAME TABLE {new} TO {old}")
    parts = ch.query(f"SELECT count() FROM system.parts WHERE active AND table = '{table}' "
                     f"AND database = currentDatabase()").result_rows[0][0]
    print(f"[{table}] swapped: {copied:,} rows in {parts} parts; previous table kept as {old}",
          flush=True)


def main() -> int:
    ch = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
        send_receive_timeout=3600,
    )
    for table in sys.argv[1:] or list(TABLES):
        repartition(ch, table, TABLES[table])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
