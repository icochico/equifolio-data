"""Re-derive insider_transactions' ownership and accession from bronze.

Silver written before the key change has neither column, and the table had
already merged any two rows that matched on every other field. Bronze keeps each
Form 4's XML (`bronze/edgar/insider_transactions/dt=*/<cik>__<accession>.xml`),
loose for the last two weeks and, older than that, packed by ops:archive-bronze
into `dt=YYYY-MM-DD.tar.zst`. This re-parses both from a date onward and writes
corrected silver; with --load it loads it, and the load removes the legacy rows
(ownership '' and accession '') whose trade now carries an ownership.

Per partition dt >= --from that still holds a crawl part (`part-*.parquet`)
without an `ownership` column:
  1. parse every bronze XML of the day into rows, with the filed date the old
     silver gave the same transaction (the XML does not carry it; the partition
     date is the fallback);
  2. require every old row's (symbol, insider_name, txn_date, code, shares,
     price) to be among them. If one is missing (no bronze for it, or it no
     longer parses) the partition is left as it is and the missing keys are
     printed: nothing is written, so a rebuild cannot bring legacy twins back;
  3. write the rows as a new part and move the old parts aside as
     `<name>.pre-ownership`, so a rebuild does not load them beside the new ones.
Partitions with no crawl part in the old format are skipped, so a rerun is safe.
Every partition skipped, and why, is printed. The bulk data sets' `data.parquet`
is not touched: rerun `python -m src.ingest.form4_bulk` for the quarters; its
load supersedes the legacy rows itself.

    python scripts/backfill_insider_ownership.py --from 2026-09-01 --dry-run
    python scripts/backfill_insider_ownership.py --from 2026-09-01 --load
    python scripts/backfill_insider_ownership.py --supersede-only [--dry-run]
"""
from __future__ import annotations

import argparse
import os
import sys
import tarfile
import time
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.ingest.form4 import _SCHEMA, insider_rows  # noqa: E402
from src.load.bronze_archive import SUFFIX  # noqa: E402

#: One bronze file: (file stem `<cik>__<accession>`, XML text).
Entry = tuple[str, str]


def _dated(name: str) -> str | None:
    """The partition's date, or None when its name is not a run date."""
    try:
        date.fromisoformat(name[:10])
    except ValueError:
        return None
    return name


def _read_archive(path: Path) -> list[Entry]:
    """The XMLs of a `dt=*.tar.zst`, read the way bronze_archive wrote it."""
    import zstandard

    out: list[Entry] = []
    with open(path, "rb") as fh, zstandard.ZstdDecompressor().stream_reader(fh) as zr, \
            tarfile.open(fileobj=zr, mode="r|") as tar:
        for m in tar:
            if m.isfile() and m.name.endswith(".xml"):
                out.append((Path(m.name).stem, tar.extractfile(m).read().decode()))
    return out


def bronze_partitions(data_dir: Path, start: str, out=print) -> list[tuple[str, list[Entry]]]:
    """(dt, XMLs) for each bronze partition dated `start` or later, loose or
    archived. A partition that is not named for a run date is reported."""
    base = data_dir / "bronze" / "edgar" / "insider_transactions"
    found: dict[str, Path] = {}
    for p in sorted(base.glob("dt=*")):
        stem = p.name[3:].removesuffix(SUFFIX)
        dt = _dated(stem)
        if dt is None:
            out(f"skipped {p.name}: not named for a run date")
        elif dt[:10] >= start and (p.is_dir() or p.name.endswith(SUFFIX)):
            found.setdefault(dt, p)
    parts = []
    for dt, p in sorted(found.items()):
        if p.is_dir():
            parts.append((dt, [(f.stem, f.read_text()) for f in sorted(p.glob("*.xml"))]))
        else:
            parts.append((dt, _read_archive(p)))
    return parts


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


def _key(r: dict) -> tuple:
    return (r["symbol"], r["insider_name"], r["txn_date"], r["code"], r["shares"], r["price"])


def rederive(entries: list[Entry], dt: str, filed_of: dict[tuple, str],
             aliases: dict[str, list[str]] | None = None) -> list[dict]:
    """Corrected rows for one partition's bronze filings (pure)."""
    rows: list[dict] = []
    for stem, xml in entries:
        accession = stem.split("__", 1)[-1]
        try:
            parsed = insider_rows(xml, dt[:10], aliases, accession=accession)
        except ET.ParseError:
            continue
        for r in parsed:
            r["filed"] = filed_of.get(_key(r), dt[:10])
            rows.append(r)
    return rows


def backfill_partition(data_dir: Path, dt: str, entries: list[Entry], aliases=None,
                       dry_run: bool = False, out=print) -> Path | None:
    """Write dt's corrected part and set the old ones aside. Returns the new part."""
    import polars as pl

    old = _old_parts(data_dir, dt)
    if not old:
        out(f"dt={dt}: skipped, no crawl part in the old format")
        return None
    filed_of = _filed_by_key(old)
    rows = rederive(entries, dt, filed_of, aliases)
    missing = sorted(set(filed_of) - {_key(r) for r in rows}, key=str)
    if missing:
        out(f"dt={dt}: skipped, {len(missing):,} old rows have no row in {len(entries)} "
            f"bronze filings; nothing written. First: {missing[:3]}")
        return None
    out(f"dt={dt}: {len(filed_of):,} old keys -> {len(rows):,} rows from {len(entries)} filings")
    if dry_run:
        return None
    new = (data_dir / "silver" / "insider_transactions" / f"dt={dt}"
           / f"part-{time.time_ns()}.parquet")
    pl.DataFrame(rows, schema={k: getattr(pl, v) for k, v in _SCHEMA.items()}).write_parquet(new)
    for p in old:
        p.rename(p.with_name(p.name + ".pre-ownership"))
    return new


def _client():  # pragma: no cover - db
    import clickhouse_connect

    return clickhouse_connect.get_client(
        host=os.environ.get("CLICKHOUSE_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", "8123")),
        username=os.environ.get("CLICKHOUSE_USER", "default"),
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        database=os.environ.get("CLICKHOUSE_DB", "findata"),
        send_receive_timeout=3600)


def load_parts(ch, data_dir: Path, parts: list[tuple[str, Path]], out=print) -> None:
    """Load the new parts. Each load removes the legacy rows it supersedes."""
    from src.load import clickhouse

    for dt, path in parts:
        n = clickhouse.load(ch, "insider_transactions", dt, str(data_dir), files=[path])
        out(f"dt={dt}: loaded {n:,} rows")


def _aliases() -> dict[str, list[str]]:  # pragma: no cover - db
    from src.db import pg
    from src.runtime import _issuer_tickers

    with pg.connect() as conn:
        return _issuer_tickers(conn)


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - db
    from src.load import clickhouse

    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--from", dest="start", help="first bronze dt, YYYY-MM-DD")
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "./data"))
    ap.add_argument("--dry-run", action="store_true", help="count only; write nothing")
    ap.add_argument("--load", action="store_true", help="load the new parts into ClickHouse")
    ap.add_argument("--supersede-only", action="store_true",
                    help="only delete legacy rows that have an ownership twin")
    ap.add_argument("--no-aliases", action="store_true",
                    help="skip the symbols-master lookup (cross-listed tickers)")
    a = ap.parse_args(argv)
    if a.supersede_only:
        ch = _client()
        n = clickhouse.legacy_twins(ch)
        print(f"legacy rows with an ownership twin: {n:,}")
        if not a.dry_run:
            print(f"removed: {clickhouse.supersede_insider(ch):,}")
        return 0
    if not a.start:
        ap.error("--from is required")
    data_dir = Path(a.data_dir)
    aliases = None if a.no_aliases else _aliases()
    new_parts: list[tuple[str, Path]] = []
    for dt, entries in bronze_partitions(data_dir, a.start):
        p = backfill_partition(data_dir, dt, entries, aliases, dry_run=a.dry_run)
        if p:
            new_parts.append((dt, p))
    if a.load and not a.dry_run:
        ch = _client()
        load_parts(ch, data_dir, new_parts)
        print(f"legacy rows still twinned: {clickhouse.legacy_twins(ch):,}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
