"""Re-stamp the `symbol` column on already-ingested ownership silver.

13F holdings identify a security by CUSIP, and there is no free CUSIP↔ticker
feed, so `ingest/thirteenf.py` resolves the ticker at write time from the
`cusip_map` table. That map is itself bootstrapped *from* the holdings
(`bootstrap:cusip`), which means the first ingest of any filing necessarily runs
against an empty or incomplete map and writes `symbol = ""`. Nothing ever went
back to fix those rows.

The consequence is worse than a blank column. `institutional_holdings` is a
ReplacingMergeTree keyed on `(symbol, period_end, holder_cik)`: with every
symbol empty, one filer's whole quarter — hundreds of distinct positions —
collapses to a single surviving row. 177k silver rows served 1,643.

This module closes the loop: read the CUSIP map, fill what it can on the silver
Parquet (the source of truth), and let the caller reload the affected partitions.
`fill_symbols` is pure and tested; the file/partition helpers do the I/O.

CLI:  python -m src.transform.remap [--data-dir DIR] [--dry-run]
"""
from __future__ import annotations

import glob
import os
from pathlib import Path
from typing import NamedTuple

#: Silver datasets whose rows carry a CUSIP that resolves to a ticker.
REMAPPABLE = ("institutional_holdings", "activist_positions")


def fill_symbols(rows: list[dict], cusip_map: dict[str, str]) -> tuple[list[dict], int]:
    """Fill blank `symbol` values from `cusip_map`; return (rows, filled count).

    A row that already carries a symbol is left alone — a later ingest may have
    resolved it against a better map, and this job is not the authority. A CUSIP
    the map does not know stays blank rather than guessing: an unmapped holding
    is honest, a wrong ticker silently misattributes someone's position.
    """
    filled = 0
    out = []
    for row in rows:
        if not (row.get("symbol") or "").strip():
            ticker = cusip_map.get((row.get("cusip") or "").strip())
            if ticker:
                row = {**row, "symbol": ticker}
                filled += 1
        out.append(row)
    return out, filled


def distinct_issuers(data_dir: str, dataset: str) -> list[dict]:
    """Every (cusip, issuer) pair in a dataset's silver, for the CUSIP bootstrap.

    Read from silver rather than ClickHouse so the map can be built before — or
    without — a serving layer, and so it sees the rows the collapsed table lost.
    """
    import polars as pl

    files = _files(data_dir, dataset)
    if not files:
        return []
    # Reduced a part at a time: all of them scanned at once took 5.5 GB for
    # 300,000 pairs, more than the scheduler's container has.
    pairs = None
    for f in files:
        part = (pl.read_parquet(f, columns=["cusip", "issuer"])
                .filter(pl.col("issuer") != "").unique())
        pairs = part if pairs is None else pl.concat([pairs, part]).unique()
    return pairs.to_dicts()


class Change(NamedTuple):
    """One rewritten silver part: its path, whether it had been loaded before
    the rewrite, and the rows the rewrite changed."""
    path: str
    was_loaded: bool
    rows: object  # polars.DataFrame


_CHANGED = "_remap_changed"

#: Columns identifying one position. Lines sharing these are one holding split
#: by investment discretion / other managers, and must be summed.
_POSITION_KEY = ("holder_cik", "cusip", "period_end", "filed")


def consolidate(df):
    """Sum an ingest's repeated info-table lines into one row per position.

    Silver written before `thirteenf.consolidate_positions` existed holds one row
    per info-table line. That is not merely verbose: the serving table is a
    ReplacingMergeTree keyed on `(symbol, period_end, holder_cik)`, so on merge
    it keeps *one* of a filer's 24 Texas Instruments lines and discards the rest
    — reporting a fraction of the position as the whole of it.

    `value` is summed only where it is present: a group of all-null values stays
    null, because a summed zero would read as a position worth nothing.
    """
    import polars as pl

    key = [c for c in _POSITION_KEY if c in df.columns]
    if len(key) != len(_POSITION_KEY):
        return df  # not an ownership frame; nothing to consolidate
    others = [c for c in df.columns if c not in key and c not in ("shares", "value")]
    aggs = [pl.col(c).first() for c in others]
    aggs.append(pl.col("shares").sum().alias("shares"))
    if "value" in df.columns:
        aggs.append(
            pl.when(pl.col("value").is_null().all())
            .then(None)
            .otherwise(pl.col("value").sum())
            .alias("value")
        )
    return df.group_by(key, maintain_order=True).agg(aggs).select(df.columns)


def _repeats(part, columns) -> bool:
    """Whether any position has more than one line in a scanned part."""
    import polars as pl

    if any(c not in columns for c in _POSITION_KEY):
        return False
    # Hashed: the four columns themselves, grouped, take several times as much.
    # Two positions that share a hash only cost a rewrite that changes nothing.
    seen = part.select(pl.struct(_POSITION_KEY).hash().alias("h")).collect()["h"]
    return seen.n_unique() < len(seen)


def remap_file(path: str | os.PathLike[str], cusip_map: dict[str, str],
               dry_run: bool = False, changes: list | None = None) -> int:
    """Fill blank symbols in one Parquet part. Returns rows filled.

    The rewrite is tmp-file-plus-rename, matching how silver is written
    everywhere else: a crash mid-write must not leave a half-file where the
    lake's source of truth should be.

    `changes`, when given, receives a `Change` for a rewritten part: the rows
    the rewrite filled or summed, for the caller to load on their own. The
    part's other rows are already in ClickHouse, and reloaded they would come
    back with a fresh `ingested_at` and outrank repairs made there.

    The change is written beside the part (`pending`) before the part is
    rewritten, and stays until the caller has reloaded it (`clear_pending`).
    Once rewritten, the part has no blanks left to find: a reload that failed,
    or a run that stopped before it, would otherwise never be tried again.
    """
    import polars as pl

    path = Path(path)
    columns = pl.read_parquet_schema(path)
    if "symbol" not in columns or "cusip" not in columns:
        return 0

    # Most parts have nothing to change, and are read no further than the
    # columns that say so: each in full, grouped, took 3.2 GB for the largest.
    part = pl.scan_parquet(path)
    filled = (part.filter(pl.col("symbol").fill_null("").str.strip_chars() == "")
              .select(pl.col("cusip").str.strip_chars()
                      .replace_strict(cusip_map, default=None, return_dtype=pl.Utf8)
                      .is_not_null().sum()).collect().item())
    if dry_run:
        return int(filled)
    repeats = _repeats(part, columns)
    if not filled and not repeats:
        return 0
    df = pl.read_parquet(path)

    blank = pl.col("symbol").fill_null("").str.strip_chars() == ""
    mapped = pl.col("cusip").str.strip_chars().replace_strict(cusip_map, default=None)
    key = [c for c in _POSITION_KEY if c in df.columns]
    summed = (pl.len().over(key) > 1) if repeats else pl.lit(False)
    out = df.with_columns(
        pl.when(blank).then(mapped.fill_null(pl.col("symbol"))).otherwise(pl.col("symbol"))
        .alias("symbol"),
        ((blank & mapped.is_not_null()) | summed).alias(_CHANGED),
    )
    # Consolidate in the same rewrite: a partition reloaded with unsummed lines
    # would lose all but one of them at merge time regardless of its symbol.
    del df
    if repeats:
        out = consolidate(out)
    changed = out.filter(pl.col(_CHANGED)).drop(_CHANGED)
    out = out.drop(_CHANGED)
    from src.load import clickhouse

    was_loaded = clickhouse.is_loaded(str(path))
    _write_pending(path, was_loaded, changed)
    tmp = path.with_suffix(".parquet.tmp")
    # The part keeps its write time: a rebuild reloads parts in write order
    # (`rebuild.parts`), and stamped as now an old 13F would load after the
    # restatement that superseded it. Its loaded marker goes, so a load that
    # skips loaded parts still inserts the corrected rows.
    written = path.stat().st_mtime_ns
    out.write_parquet(tmp)
    os.replace(tmp, path)
    os.utime(path, ns=(written, written))
    Path(clickhouse.loaded_marker(str(path))).unlink(missing_ok=True)
    if changes is not None:
        changes.append(Change(str(path), was_loaded, changed))
    return int(filled)


def _pending_rows(path) -> str:
    # Not *.parquet: every silver reader globs those as parts of the partition.
    return f"{path}.remap-pending"


def _pending_whole(path) -> str:
    return f"{path}.remap-whole"


def _write_pending(path: Path, was_loaded: bool, rows) -> None:
    """Record a part's change before the part is rewritten. A change still
    pending from an earlier run is kept alongside the new one."""
    import polars as pl

    rows_at = Path(_pending_rows(path))
    if rows_at.exists():
        rows = pl.concat([pl.read_parquet(rows_at), rows], how="vertical_relaxed")
    tmp = Path(f"{rows_at}.tmp")
    rows.write_parquet(tmp)
    os.replace(tmp, rows_at)
    if not was_loaded:
        Path(_pending_whole(path)).touch()


def pending(data_dir: str, dataset: str) -> list[Change]:
    """Every rewritten part of a dataset whose reload has not finished."""
    import polars as pl

    out = []
    for at in sorted(glob.glob(os.path.join(data_dir, "silver", dataset, "dt=*",
                                            "*.parquet.remap-pending"))):
        path = at.removesuffix(".remap-pending")
        out.append(Change(path, not os.path.exists(_pending_whole(path)), pl.read_parquet(at)))
    return out


def clear_pending(change: Change) -> None:
    """The change is in ClickHouse: forget it."""
    Path(_pending_whole(change.path)).unlink(missing_ok=True)
    Path(_pending_rows(change.path)).unlink(missing_ok=True)


def remap_dataset(data_dir: str, dataset: str, cusip_map: dict[str, str],
                  dry_run: bool = False, changes: list | None = None) -> dict[str, int]:
    """Remap every silver partition of a dataset. Returns partition date → rows filled.

    Partitions with nothing to fill are omitted, so the result doubles as the
    list of partitions the caller needs to reload into ClickHouse.
    """
    touched: dict[str, int] = {}
    for path in _files(data_dir, dataset):
        n = remap_file(path, cusip_map, dry_run=dry_run, changes=changes)
        if n:
            dt = Path(path).parent.name.split("=", 1)[-1]
            touched[dt] = touched.get(dt, 0) + n
    return touched


def _files(data_dir: str, dataset: str) -> list[str]:
    return sorted(glob.glob(os.path.join(data_dir, "silver", dataset, "dt=*", "*.parquet")))


if __name__ == "__main__":  # pragma: no cover - operator entry point
    import argparse

    from src.db import pg

    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", "./data"))
    ap.add_argument("--dry-run", action="store_true", help="report without rewriting")
    args = ap.parse_args()

    with pg.connect() as conn:
        cmap = pg.cusip_map(conn)
    print(f"cusip_map: {len(cmap)} entries")
    for dataset in REMAPPABLE:
        touched = remap_dataset(args.data_dir, dataset, cmap, dry_run=args.dry_run)
        total = sum(touched.values())
        print(f"{dataset}: {total} rows filled across {len(touched)} partitions")
        for dt, n in sorted(touched.items()):
            print(f"  dt={dt}: {n}")
