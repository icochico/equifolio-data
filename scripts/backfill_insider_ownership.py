"""Re-derive insider_transactions' ownership and accession from bronze.

Silver written before the key change has neither column, and the table had
already merged any two rows that matched on every other field. Bronze keeps each
Form 4's XML (`bronze/edgar/insider_transactions/dt=*/<cik>__<accession>.xml`),
so this re-parses the XMLs from a date onward and writes corrected silver, then
(with --load) loads it and removes the blank-ownership rows it supersedes.

Per partition dt >= --from that still holds a crawl part (`part-*.parquet`)
without an `ownership` column:
  1. parse every bronze XML of the day into rows, with the filed date the old
     silver gave the same transaction (the XML does not carry it; the partition
     date is the fallback);
  2. write them as a new part;
  3. move the old parts aside as `<name>.pre-ownership`, so a rebuild from silver
     does not load them beside the new ones. Only when the new part has at least
     as many rows: fewer means the old rows were not all from bronze, and they
     stay.
Partitions already holding only parts with the column are skipped, so a rerun is
safe. The bulk data sets' `data.parquet` is not touched: rerun
`python -m src.ingest.form4_bulk <quarter>` for those.

With --load, each new part goes into insider_transactions, then blank-ownership
rows whose (symbol, txn_date, insider_name, code, price, shares) also exist with
an ownership are deleted: the same trade, now carrying what it was. Run it after
scripts/migrate_insider_key.py and after the code that writes the columns is live.

    python scripts/backfill_insider_ownership.py --from 2026-09-01 --dry-run
    python scripts/backfill_insider_ownership.py --from 2026-09-01 --load
"""
from __future__ import annotations

import argparse
import os
import sys
import time
import xml.etree.ElementTree as ET
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.ingest.form4 import _SCHEMA, insider_rows  # noqa: E402

KEY = "symbol, txn_date, insider_name, code, price, shares"
SUPERSEDE = (f"ALTER TABLE insider_transactions DELETE "
             f"WHERE ownership = '' AND ({KEY}) IN "
             f"(SELECT {KEY} FROM insider_transactions WHERE ownership != '') "
             "SETTINGS mutations_sync = 1")
COUNT_SUPERSEDED = (f"SELECT count() FROM insider_transactions FINAL "
                    f"WHERE ownership = '' AND ({KEY}) IN "
                    f"(SELECT {KEY} FROM insider_transactions FINAL WHERE ownership != '')")


def bronze_partitions(data_dir: Path, start: str) -> list[tuple[str, list[Path]]]:
    """(dt, XML files) for each bronze partition dated `start` or later."""
    base = data_dir / "bronze" / "edgar" / "insider_transactions"
    out = []
    for d in sorted(base.glob("dt=*")):
        dt = d.name[3:]
        if dt >= start:
            out.append((dt, sorted(d.glob("*.xml"))))
    return out


def _old_parts(data_dir: Path, dt: str) -> list[Path]:
    import pyarrow.parquet as pq

    part_dir = data_dir / "silver" / "insider_transactions" / f"dt={dt}"
    return [p for p in sorted(part_dir.glob("part-*.parquet"))
            if "ownership" not in pq.read_schema(p).names]


def _filed_by_key(parts: list[Path]) -> dict[tuple, str]:
    """The filed date the old silver gave each transaction."""
    import polars as pl

    out: dict[tuple, str] = {}
    for p in parts:
        for r in pl.read_parquet(p).iter_rows(named=True):
            out[(r["symbol"], r["insider_name"], r["txn_date"], r["code"],
                 r["shares"], r["price"])] = r["filed"]
    return out


def rederive(xmls: list[Path], dt: str, filed_of: dict[tuple, str],
             aliases: dict[str, list[str]] | None = None) -> list[dict]:
    """Corrected rows for one partition's bronze filings (pure but for the reads)."""
    rows: list[dict] = []
    for path in xmls:
        accession = path.stem.split("__", 1)[-1]
        try:
            parsed = insider_rows(path.read_text(), dt, aliases, accession=accession)
        except ET.ParseError:
            continue
        for r in parsed:
            k = (r["symbol"], r["insider_name"], r["txn_date"], r["code"], r["shares"], r["price"])
            r["filed"] = filed_of.get(k, dt)
            rows.append(r)
    return rows


def backfill_partition(data_dir: Path, dt: str, xmls: list[Path], aliases=None,
                       dry_run: bool = False, out=print) -> Path | None:
    """Write dt's corrected part and set the old ones aside. Returns the new part."""
    import polars as pl

    old = _old_parts(data_dir, dt)
    if not old:
        return None
    old_rows = sum(pl.read_parquet(p).height for p in old)
    rows = rederive(xmls, dt, _filed_by_key(old), aliases)
    if not rows:
        out(f"dt={dt}: no rows from {len(xmls)} XMLs; left alone")
        return None
    out(f"dt={dt}: {old_rows:,} old rows -> {len(rows):,} from {len(xmls)} filings")
    if dry_run:
        return None
    new = (data_dir / "silver" / "insider_transactions" / f"dt={dt}"
           / f"part-{time.time_ns()}.parquet")
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(new)
    if len(rows) >= old_rows:
        for p in old:
            p.rename(p.with_name(p.name + ".pre-ownership"))
    else:
        out(f"dt={dt}: fewer rows than before; old parts kept")
    return new


def load_and_supersede(ch, data_dir: Path, parts: list[tuple[str, Path]], out=print) -> None:
    from src.load import clickhouse

    for dt, path in parts:
        n = clickhouse.load(ch, "insider_transactions", dt, str(data_dir), files=[path])
        out(f"dt={dt}: loaded {n:,} rows")
    gone = int(ch.query(COUNT_SUPERSEDED).result_rows[0][0])
    out(f"blank-ownership rows superseded: {gone:,}")
    ch.command(SUPERSEDE)


def _aliases() -> dict[str, list[str]]:  # pragma: no cover - db
    from src.db import pg
    from src.runtime import _issuer_tickers

    with pg.connect() as conn:
        return _issuer_tickers(conn)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - db
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--from", dest="start", required=True, help="first bronze dt, YYYY-MM-DD")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "./data"))
    ap.add_argument("--dry-run", action="store_true", help="count only; write nothing")
    ap.add_argument("--load", action="store_true", help="load the new parts into ClickHouse")
    ap.add_argument("--no-aliases", action="store_true",
                    help="skip the symbols-master lookup (cross-listed tickers)")
    a = ap.parse_args(argv)
    data_dir = Path(a.data_dir)
    aliases = None if a.no_aliases else _aliases()
    new_parts: list[tuple[str, Path]] = []
    for dt, xmls in bronze_partitions(data_dir, a.start):
        p = backfill_partition(data_dir, dt, xmls, aliases, dry_run=a.dry_run)
        if p:
            new_parts.append((dt, p))
    if a.load and not a.dry_run:
        import clickhouse_connect

        ch = clickhouse_connect.get_client(
            host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
            port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
            username=os.environ.get("CLICKHOUSE_USER", "default"),
            password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
            database=os.environ.get("CLICKHOUSE_DB", "findata"),
            send_receive_timeout=3600)
        load_and_supersede(ch, data_dir, new_parts)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
