"""Which 13F report stands for each manager's quarter.

A restatement replaces the whole earlier report (`thirteenf.resolve_amendments`),
and what it leaves out was sold or never held. The readers resolve that among
the filings they have in hand, and drop what a restatement they just read
replaced. Neither reaches the rest: an original in one SEC bulk window and its
restatement in the next each stood in their own, and silver written before
either still holds the replaced rows, so any reload put them back.

So every reader records the filings it saw here, and `clickhouse.load` leaves
out rows filed before the report that stands. Kept in the lake, not the
database: it has to survive a rebuild, which reloads all of silver.

A report replaced the day it was filed has the date of the one that stands, so
the date cannot tell their rows apart (88 manager-quarters in the 2026 bulk
windows; Sixth Street's June 2026 list was Charles Schwab's, $751bn, until its
restatement that afternoon). For those the record keeps when the replacement
was read: parts of the lake written before then may hold either report, so
their rows of that date are left out, and the reader writes the right ones next.

    python -m src.ingest.thirteenf_standing            # what is outdated in ClickHouse
"""
from __future__ import annotations

import os
import time
from collections.abc import Iterable
from pathlib import Path

#: Datasets read from 13F filings, whose rows carry holder_cik, period_end, filed.
DATASETS = frozenset({"institutional_holdings", "institutional_option_positions"})

#: (manager CIK, quarter end) -> date the standing report was filed.
Standing = dict[tuple[int, str], str]

#: (manager CIK, quarter end, date) replaced within that day -> when the
#: replacement was first read, in ns.
SameDay = dict[tuple[int, str, str], int]


def _dir(data_dir) -> Path:
    # Not under silver/: this is no dataset, and load:all loads what it finds there.
    return Path(data_dir) / "reference" / "thirteenf_standing"


def read(data_dir) -> Standing:
    """The latest original or restatement recorded for each manager's quarter."""
    import polars as pl

    files = sorted(_dir(data_dir).glob("*.parquet"))
    if not files:
        return {}
    df = (pl.concat([pl.read_parquet(f) for f in files])
          .group_by("holder_cik", "period_end").agg(pl.col("filed").max()))
    return {(c, p): f for c, p, f in df.select("holder_cik", "period_end", "filed").iter_rows()}


def read_same_day(data_dir) -> SameDay:
    """Reports replaced on the day they were filed."""
    import polars as pl

    files = sorted((_dir(data_dir) / "same_day").glob("*.parquet"))
    if not files:
        return {}
    df = pl.concat([pl.read_parquet(f) for f in files]).group_by("holder_cik", "period_end", "filed").agg(
        pl.col("read_ns").min())
    return {(c, p, f): n for c, p, f, n in df.select("holder_cik", "period_end", "filed", "read_ns").iter_rows()}


def record_same_day(data_dir, filings: Iterable[dict], now_ns: int | None = None) -> int:
    """Record the quarters for which two whole reports carry one date, a report
    marked `foreign` (another filer's table) among them. To be called before
    the rows that stand are written. Returns how many are new."""
    import polars as pl

    seen: dict[tuple[int, str, str], set[str]] = {}
    for f in filings:
        if f.get("amendment") == "NEW HOLDINGS" or not f["period_end"] or not f["filed"]:
            continue
        seen.setdefault((int(f["cik"]), _iso(f["period_end"]), _iso(f["filed"])), set()).add(f["accession"])
    known = read_same_day(data_dir)
    new = [k for k, accs in seen.items() if len(accs) > 1 and k not in known]
    if not new:
        return 0
    now_ns = now_ns or time.time_ns()
    out = _dir(data_dir) / "same_day" / f"part-{time.time_ns()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    pl.DataFrame([(*k, now_ns) for k in new], orient="row",
                 schema={"holder_cik": pl.Int64, "period_end": pl.Utf8, "filed": pl.Utf8, "read_ns": pl.Int64},
                 ).write_parquet(tmp)
    os.replace(tmp, out)
    return len(new)


def _iso(d) -> str:
    d = str(d)
    return f"{d[:4]}-{d[4:6]}-{d[6:]}" if len(d) == 8 and d.isdigit() else d


def record(data_dir, filings: Iterable[dict]) -> int:
    """Record filings as `resolve_amendments` takes them. A NEW HOLDINGS
    amendment adds to whatever stands, so it moves nothing. Returns how many
    quarters' standing report this changed."""
    import polars as pl

    known = read(data_dir)
    new: Standing = {}
    for f in filings:
        if f.get("amendment") == "NEW HOLDINGS" or not f["period_end"] or not f["filed"]:
            continue
        key, filed = (int(f["cik"]), _iso(f["period_end"])), _iso(f["filed"])
        if filed > max(known.get(key, ""), new.get(key, "")):
            new[key] = filed
    if not new:
        return 0
    out = _dir(data_dir) / f"part-{time.time_ns()}.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".tmp")
    pl.DataFrame([(c, p, f) for (c, p), f in new.items()], orient="row",
                 schema={"holder_cik": pl.Int64, "period_end": pl.Utf8, "filed": pl.Utf8},
                 ).write_parquet(tmp)
    os.replace(tmp, out)
    return len(new)


def outdated(standing: Standing, names: list[str], row: list,
             same_day: SameDay | None = None, written_ns: int = 0) -> bool:
    """Whether a row about to be loaded, from a part written at `written_ns`, is
    from a report since replaced."""
    cik, period, filed = (row[names.index(c)] for c in ("holder_cik", "period_end", "filed"))
    key = (int(cik), str(period))
    if str(filed) < standing.get(key, ""):
        return True
    return bool(same_day) and written_ns < same_day.get((*key, str(filed)), 0)


def outdated_reports(ch, standing: Standing) -> list[tuple[int, str, str, str, int]]:
    """(cik, manager, quarter, filed, rows) of each replaced report still in ClickHouse."""
    held = ch.query(
        "SELECT holder_cik, any(holder_name), toString(period_end), toString(filed), count() "
        "FROM institutional_holdings FINAL GROUP BY holder_cik, period_end, filed").result_rows
    return sorted((int(c), n, p, f, int(k)) for c, n, p, f, k in held
                  if f < standing.get((int(c), p), ""))


if __name__ == "__main__":  # pragma: no cover - operator entry point
    from src.cli import _ch_client

    found = outdated_reports(_ch_client(), read(os.environ.get("DATA_DIR", "./data")))
    for cik, name, period, filed, rows in found:
        print(f"{cik}\t{name}\t{period}\t{filed}\t{rows}")
    print(f"{len(found)} replaced reports, {sum(r[4] for r in found)} rows")
