"""Rebuild company_guidance with scope in its sort key.

The table is a ReplacingMergeTree keyed (symbol, metric, basis, period_end,
filed, accession), so a release's fourth-quarter outlook and its full-year
outlook, both ending on 31 December for a December filer, collapse into one
row on merge. The parser used to drop the second of the two itself; now that it
keeps both, the table must too. The new key adds scope after basis.

Same procedure as scripts/rekey_metric_values.py: copy into a new table, check,
swap atomically, keep the old table as `company_guidance__old_<date>`. Nothing
is dropped. Already rekeyed: skipped, so the script is safe to rerun.

Run before re-reading any release with the new parser, and when nothing writes
to the table (the guidance and earnings-flash jobs): it refuses to swap if the
source moved during the copy.

    python scripts/rekey_company_guidance.py
"""
from __future__ import annotations

import os
from datetime import date

TABLE = "company_guidance"
OLD_KEY = "ORDER BY (symbol, metric, basis, period_end, filed, accession)"
NEW_KEY = "ORDER BY (symbol, metric, basis, scope, period_end, filed, accession)"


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
        print(f"[{TABLE}] already keyed on scope; nothing to do", flush=True)
        return
    new, old = f"{TABLE}__rekey", f"{TABLE}__old_{date.today():%Y%m%d}"
    ch.command(f"DROP TABLE IF EXISTS {new}")
    ch.command(rekeyed_ddl(create, new))
    before = ch.query(f"SELECT count() FROM {TABLE}").result_rows[0][0]
    ch.command(f"INSERT INTO {new} SELECT * FROM {TABLE}")
    if ch.query(f"SELECT count() FROM {TABLE}").result_rows[0][0] != before:
        ch.command(f"DROP TABLE {new}")
        raise SystemExit(f"[{TABLE}] the source moved during the copy: something wrote. Nothing swapped.")
    # The new key keeps rows the old one collapsed, so the check is the
    # source's distinct new keys against the copy, deduplicated.
    want = ch.query(f"SELECT count() FROM (SELECT DISTINCT symbol, metric, basis, scope, period_end, "
                    f"filed, accession FROM {TABLE})").result_rows[0][0]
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
