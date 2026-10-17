"""Rebuild metric_values with period_type in its sort key.

The table is a ReplacingMergeTree keyed (metric, symbol, dt), so two rows of
one metric on one date collapse on merge whatever their period_type: a
December year-end's annual row and its fourth-quarter row replaced each other,
and the trailing-year (`ttm`) rows the engine now writes would replace the
quarterly ones. The new key is (metric, symbol, period_type, dt).

Same procedure as scripts/repartition.py: copy into a new table one metric at a
time, check, swap atomically, keep the old table as `metric_values__old_<date>`.
Nothing is dropped. Already rekeyed: skipped, so the script is safe to rerun.

Run only when nothing writes to the table (the scheduler's compute jobs): it
refuses to swap if the source moved during the copy.

    python scripts/rekey_metric_values.py
"""
from __future__ import annotations

import os
from datetime import date

TABLE = "metric_values"
OLD_KEY = "ORDER BY (metric, symbol, dt)"
NEW_KEY = "ORDER BY (metric, symbol, period_type, dt)"
COPY_SETTINGS = {"max_insert_threads": 1, "max_threads": 4,
                 "max_partitions_per_insert_block": 100_000}


def needs_rekey(create: str) -> bool:
    return NEW_KEY not in create


def rekeyed_ddl(create: str, new: str) -> str:
    """The table's CREATE statement under a new name with the new sort key."""
    if OLD_KEY not in create:
        raise ValueError(f"unexpected sort key in {TABLE}: refusing to guess")
    head, rest = create.split("\n", 1)
    if not head.rstrip().endswith(f".{TABLE}") and not head.rstrip().endswith(f" {TABLE}"):
        raise ValueError(f"unexpected CREATE header: {head!r}")
    return head.rsplit(TABLE, 1)[0] + new + "\n" + rest.replace(OLD_KEY, NEW_KEY)


def rekey(ch) -> None:  # pragma: no cover - db
    create = ch.query(f"SHOW CREATE TABLE {TABLE}").result_rows[0][0]
    if not needs_rekey(create):
        print(f"[{TABLE}] already keyed on period_type; nothing to do", flush=True)
        return
    new, old = f"{TABLE}__rekey", f"{TABLE}__old_{date.today():%Y%m%d}"
    ch.command(f"DROP TABLE IF EXISTS {new}")
    ch.command(rekeyed_ddl(create, new))
    before = ch.query(f"SELECT count() FROM {TABLE}").result_rows[0][0]
    metrics = [m for (m,) in ch.query(f"SELECT DISTINCT metric FROM {TABLE} ORDER BY metric").result_rows]
    print(f"[{TABLE}] copying {before:,} rows over {len(metrics)} metrics into {new}", flush=True)
    for m in metrics:
        ch.command(f"INSERT INTO {new} SELECT * FROM {TABLE} WHERE metric = {{m:String}}",
                   parameters={"m": m}, settings=COPY_SETTINGS)
    if ch.query(f"SELECT count() FROM {TABLE}").result_rows[0][0] != before:
        ch.command(f"DROP TABLE {new}")
        raise SystemExit(f"[{TABLE}] the source moved during the copy: something wrote. Nothing swapped.")
    # The new key keeps rows the old one collapsed, so the check is the
    # source's distinct new keys against the copy, deduplicated.
    want = ch.query(f"SELECT count() FROM (SELECT DISTINCT metric, symbol, period_type, dt "
                    f"FROM {TABLE})").result_rows[0][0]
    got = ch.query(f"SELECT count() FROM {new} FINAL").result_rows[0][0]
    if got != want:
        ch.command(f"DROP TABLE {new}")
        raise SystemExit(f"[{TABLE}] the copy holds {got:,} keys against {want:,}. Nothing swapped.")
    ch.command(f"EXCHANGE TABLES {TABLE} AND {new}")
    ch.command(f"RENAME TABLE {new} TO {old}")
    print(f"[{TABLE}] rekeyed: {got:,} rows; previous table kept as {old}", flush=True)


def main() -> int:  # pragma: no cover - db
    import clickhouse_connect

    ch = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
        send_receive_timeout=3600,
    )
    rekey(ch)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
