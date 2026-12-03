"""Rebuild insider_transactions with ownership and accession in its sort key.

The table was keyed (symbol, txn_date, insider_name, code, price, shares), so a
director's direct and indirect purchases of the same size at the same price were
one row after a merge: ANT's Christopher Liddell bought 18,072 shares at $83
directly and 18,072 more through a spouse, and only one was kept. The new key
adds ownership and accession at the end (ddl/003, ddl/057).

Same procedure as scripts/rekey_company_guidance.py: copy into the staging table
`insider_transactions_v2` (created by ddl/057 when the migrate service starts),
check, swap atomically, keep the old table as `insider_transactions__old_<date>`.
Nothing is dropped. Already swapped: skipped, so a rerun is safe. The copied rows
carry ownership '' and accession '': the rows the old key had already merged
cannot be recovered from the table, only from bronze
(scripts/backfill_insider_ownership.py).

Run it when nothing writes to the table (stop the scheduler's ownership jobs): it
refuses to swap if the source moved during the copy.

    python scripts/migrate_insider_key.py --dry-run   # counts only
    python scripts/migrate_insider_key.py             # copy, check, swap
"""
from __future__ import annotations

import os
import sys
from datetime import date

TABLE = "insider_transactions"
STAGING = "insider_transactions_v2"
NEW_KEY = "ORDER BY (symbol, txn_date, insider_name, code, price, shares, ownership, accession)"
#: The columns both tables have. The staging table fills ownership and
#: accession with their defaults.
COPIED = ("symbol, insider_name, insider_role, txn_date, code, shares, price, value, "
          "filed, ingested_at")


def needs_swap(create: str) -> bool:
    return NEW_KEY not in create


def _count(ch, sql: str) -> int:
    return int(ch.query(sql).result_rows[0][0])


def migrate(ch, dry_run: bool = False, today: date | None = None, out=print) -> str:
    """Copy and swap. Returns "swapped", "already" or "dry-run"."""
    create = ch.query(f"SHOW CREATE TABLE {TABLE}").result_rows[0][0]
    if not needs_swap(create):
        out(f"[{TABLE}] already keyed on ownership and accession; nothing to do")
        return "already"
    staging = ch.query(f"SHOW CREATE TABLE {STAGING}").result_rows[0][0]  # missing: DDL not applied
    if needs_swap(staging):
        raise SystemExit(f"[{STAGING}] lacks the new key: apply ddl/057 first. Nothing changed.")

    before = _count(ch, f"SELECT count() FROM {TABLE}")
    have = _count(ch, f"SELECT count() FROM {STAGING}")
    out(f"[{TABLE}] {before:,} rows stored; {STAGING} holds {have:,}")
    if dry_run:
        distinct = _count(ch, f"SELECT count() FROM {TABLE} FINAL")
        out(f"[{TABLE}] {distinct:,} rows after merge; dry run, nothing copied")
        return "dry-run"

    old = f"{TABLE}__old_{(today or date.today()):%Y%m%d}"
    if have:
        # Only ever a half-finished earlier copy: the staging table serves nothing.
        ch.command(f"TRUNCATE TABLE {STAGING}")
    ch.command(f"INSERT INTO {STAGING} ({COPIED}) SELECT {COPIED} FROM {TABLE}")
    if _count(ch, f"SELECT count() FROM {TABLE}") != before:
        ch.command(f"TRUNCATE TABLE {STAGING}")
        raise SystemExit(f"[{TABLE}] the source moved during the copy: something wrote. "
                         "Nothing swapped.")
    # The copy keeps ownership and accession blank, so its merged rows are the
    # source's distinct old keys.
    want = _count(ch, f"SELECT count() FROM (SELECT DISTINCT symbol, txn_date, insider_name, "
                      f"code, price, shares FROM {TABLE})")
    got = _count(ch, f"SELECT count() FROM {STAGING} FINAL")
    if got != want:
        ch.command(f"TRUNCATE TABLE {STAGING}")
        raise SystemExit(f"[{TABLE}] the copy holds {got:,} keys against {want:,}. "
                         "Nothing swapped.")
    ch.command(f"EXCHANGE TABLES {TABLE} AND {STAGING}")
    ch.command(f"RENAME TABLE {STAGING} TO {old}")
    out(f"[{TABLE}] rekeyed: {got:,} rows; previous table kept as {old}")
    return "swapped"


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - db
    import clickhouse_connect

    argv = sys.argv[1:] if argv is None else argv
    ch = clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
        send_receive_timeout=3600,
    )
    migrate(ch, dry_run="--dry-run" in argv)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
