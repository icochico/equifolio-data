"""Every 13F filer's holdings, by filer and quarter: `investor_positions`.

Two sources, one table. Quarters before `institutional_holdings` was complete
(June 2025) come from the SEC's quarterly bulk archives; later ones are copied
from `institutional_holdings`, which the daily 13F crawl keeps current. Each
quarter is a partition, built aside and swapped in whole.

CLI:  python -m src.investors.positions backfill   # the archives in bronze
      python -m src.investors.positions sync       # the recent quarters
"""
from __future__ import annotations

import os
import sys
import zipfile
from datetime import date
from pathlib import Path

#: The first quarter kept: what was held when the longest ranking, five years, starts.
FIRST = date(2021, 9, 30)
#: From here `institutional_holdings` holds the whole market.
LIVE_FROM = date(2025, 6, 30)
#: Until this date the SEC took values in thousands of dollars.
DOLLARS_FROM = "2023-01-03"
#: How many quarters the daily sync copies again: the one arriving, and the two
#: before it, for late filings and restatements.
RECENT = 3


def quarter_ends(first: date, last: date) -> list[date]:
    out, y, q = [], first.year, (first.month - 1) // 3
    ends = ((3, 31), (6, 30), (9, 30), (12, 31))
    while (d := date(y, *ends[q])) <= last:
        out.append(d)
        q += 1
        if q == 4:
            y, q = y + 1, 0
    return out


def live_ticker(symbol: str, traded: set[str]) -> str:
    """The ticker a mapped code trades under. A company that changed CUSIP keeps
    a placeholder for the old one (XOMXXXX), and share classes come unhyphenated
    (BRKB). Whether the pairing is right is checked later, by price. Pure."""
    if not symbol or symbol in traded:
        return symbol
    # Four letters are added, sometimes more; LRCXXXXX is LRCX.
    for n in (4, 5, 6, 3):
        if (bare := symbol[:-n]) in traded and symbol[-n:] in ("X" * n, "Z" * n):
            return bare
    if len(symbol) > 2 and symbol[-1] in "ABC" and f"{symbol[:-1]}-{symbol[-1]}" in traded:
        return f"{symbol[:-1]}-{symbol[-1]}"
    return symbol


def traded_symbols(ch) -> set[str]:
    return {r[0] for r in ch.query("SELECT DISTINCT symbol FROM eod_bars WHERE dt >= '2021-09-01'").result_rows}


def in_dollars(df):
    """Values in dollars, whoever filed them how. Pure.

    Before 2023 the form asked for thousands and most obliged; since, for
    dollars, and most oblige. So each filing's prices (value over shares) are
    set against the middle one of the same security and quarter, and a filing
    a thousand times out on most of its rows is put right.
    """
    import polars as pl

    df = df.with_columns(
        pl.when(pl.col("filed") < DOLLARS_FROM).then(pl.col("value") * 1000).otherwise(pl.col("value")).alias("value"))
    keys = ["holder_cik", "period_end", "filed"]
    priced = df.filter((pl.col("value") > 0) & (pl.col("shares") > 0)).with_columns(
        (pl.col("value") / pl.col("shares")).alias("px"))
    market = priced.group_by("period_end", "cusip").agg(pl.col("px").median().alias("mid"))
    off = (priced.join(market, on=["period_end", "cusip"])
           .group_by(keys).agg((pl.col("px") / pl.col("mid")).median().alias("off"))
           .with_columns(pl.when(pl.col("off") > 300).then(1e-3)
                         .when(pl.col("off") < 1 / 300).then(1e3).otherwise(1.0).alias("fix")))
    return (df.join(off.select(*keys, "fix"), on=keys, how="left")
            .with_columns(pl.col("value") * pl.col("fix").fill_null(1.0)).drop("fix"))


def _tables(path: Path):
    import polars as pl

    def tsv(z, members, name, columns):
        with z.open(members[name]) as fh:
            return pl.read_csv(fh, separator="\t", columns=columns, quote_char=None, truncate_ragged_lines=True,
                               schema_overrides={c: pl.Utf8 for c in columns})

    with zipfile.ZipFile(path) as z:
        m = {Path(n).name.upper(): n for n in z.namelist()}
        return (
            tsv(z, m, "SUBMISSION.TSV", ["ACCESSION_NUMBER", "FILING_DATE", "SUBMISSIONTYPE", "CIK", "PERIODOFREPORT"]),
            tsv(z, m, "COVERPAGE.TSV", ["ACCESSION_NUMBER", "FILINGMANAGER_NAME", "ISAMENDMENT", "AMENDMENTTYPE"]),
            tsv(z, m, "SUMMARYPAGE.TSV", ["ACCESSION_NUMBER", "TABLEENTRYTOTAL", "TABLEVALUETOTAL"]),
            tsv(z, m, "INFOTABLE.TSV", ["ACCESSION_NUMBER", "NAMEOFISSUER", "CUSIP", "VALUE", "SSHPRNAMT",
                                        "SSHPRNAMTTYPE", "PUTCALL"]))


def standing(filings: list[dict]) -> set[str]:
    """The accessions that stand, over every archive: a restatement often
    arrives in a later one than the report it replaces."""
    from src.ingest.thirteenf import resolve_amendments

    return {f["accession"] for f in resolve_amendments(filings)[0]}


def _rows(info, subs, cover, first: date, before: date):
    """An archive's share positions, one row a filing and security."""
    import polars as pl

    from src.ingest.thirteenf_bulk import _filing_tables

    meta, names = _filing_tables(subs, cover)
    return (info.filter((pl.col("PUTCALL").fill_null("").str.strip_chars() == "")
                        & (pl.col("SSHPRNAMTTYPE").fill_null("").str.strip_chars() == "SH"))
            .select(pl.col("ACCESSION_NUMBER").alias("accession"),
                    pl.col("CUSIP").str.strip_chars().str.to_uppercase().alias("cusip"),
                    pl.col("NAMEOFISSUER").alias("issuer"),
                    pl.col("VALUE").cast(pl.Float64, strict=False).alias("value"),
                    pl.col("SSHPRNAMT").cast(pl.Float64, strict=False).alias("shares"))
            .filter((pl.col("cusip").str.len_chars() == 9) & (pl.col("shares") > 0) & (pl.col("value") >= 0))
            .group_by("accession", "cusip")
            .agg(pl.col("issuer").first(), pl.col("value").sum(), pl.col("shares").sum())
            .join(meta, on="accession").join(names, on="accession", how="left")
            .filter((pl.col("period_end") >= first.isoformat()) & (pl.col("period_end") < before.isoformat())))


def positions_of(rows, cusip_map: dict[str, str]):
    """One quarter's standing filings as `investor_positions`: a manager's
    NEW HOLDINGS amendments added to its report, values in dollars. Pure."""
    import polars as pl

    return (in_dollars(rows).group_by("holder_cik", "period_end", "cusip")
            .agg(pl.col("issuer").first(), pl.col("shares").sum(), pl.col("value").sum(), pl.col("filed").max(),
                 pl.col("holder_name").first())
            .with_columns(pl.col("cusip").replace_strict(cusip_map, default="").alias("symbol"),
                          pl.col("holder_name").fill_null(""), pl.col("issuer").fill_null("")))


def read_archives(paths: list[Path], cusip_map: dict[str, str], first: date = FIRST, before: date = LIVE_FROM):
    """Each quarter's positions in turn. An archive is some three million rows,
    so they wait on disk and only one quarter is in memory at a time."""
    import tempfile

    import polars as pl

    from src.ingest.thirteenf_bulk import window_filings

    filings: list[dict] = []
    with tempfile.TemporaryDirectory() as tmp:
        for path in paths:
            subs, cover, summary, info = _tables(path)
            filings += [f for f in window_filings(subs, cover, summary, info)
                        if first.isoformat() <= f["period_end"] < before.isoformat()]
            _rows(info, subs, cover, first, before).write_parquet(f"{tmp}/{path.stem}.parquet")
        ok = list(standing(filings))
        for period in quarter_ends(first, before):
            rows = (pl.scan_parquet(f"{tmp}/*.parquet").filter(pl.col("period_end") == period.isoformat())
                    .collect().filter(pl.col("accession").is_in(ok)))
            if len(rows):
                yield positions_of(rows, cusip_map)


def _swap(ch, table: str, period: date, fill) -> int:
    """Fill a copy of one quarter's partition, then put it in place at once."""
    new = f"{table}__new"
    ch.command(f"DROP TABLE IF EXISTS {new}")
    ch.command(f"CREATE TABLE {new} AS {table}")
    try:
        fill(new)
        n = ch.query(f"SELECT count() FROM {new}").result_rows[0][0]
        if n:
            ch.command(f"ALTER TABLE {table} REPLACE PARTITION '{period}' FROM {new}")
        return n
    finally:
        ch.command(f"DROP TABLE IF EXISTS {new}")


def store(ch, df) -> int:
    """One quarter's positions into its partition."""
    import polars as pl

    [period] = df["period_end"].unique().to_list()
    rows = df.select(
        pl.col("holder_cik").cast(pl.UInt64), pl.col("period_end").str.to_date(), "cusip", "symbol", "issuer",
        "shares", "value", pl.col("filed").str.to_date(), "holder_name").to_arrow()
    return _swap(ch, "investor_positions", date.fromisoformat(period), lambda t: ch.insert_arrow(t, rows))


def sync(ch, recent: int | None = RECENT) -> list[date]:
    """Copy the live quarters from `institutional_holdings`: the `recent` newest
    and any missing here, or all of them. Returns the quarters copied."""
    live = [r[0] for r in ch.query(
        "SELECT period_end FROM institutional_holdings WHERE period_end >= {f:Date} GROUP BY period_end "
        "HAVING uniqExact(holder_cik) > 100 ORDER BY period_end DESC", parameters={"f": LIVE_FROM}).result_rows]
    ends = set(quarter_ends(LIVE_FROM, date.today()))
    live = [d for d in live if d in ends]
    have = {r[0] for r in ch.query("SELECT DISTINCT period_end FROM investor_positions").result_rows}
    todo = live if recent is None else [d for i, d in enumerate(live) if i < recent or d not in have]
    traded = traded_symbols(ch)
    raw = [r[0] for r in ch.query("SELECT DISTINCT symbol FROM institutional_holdings").result_rows]
    renamed = {s: live for s in raw if (live := live_ticker(s, traded)) != s}
    for period in todo:
        _swap(ch, "investor_positions", period, lambda t, p=period: ch.command(
            f"INSERT INTO {t} SELECT holder_cik, period_end, cusip, "
            "transform(any(symbol), {raw:Array(String)}, {live:Array(String)}, any(symbol)), any(issuer), sum(shares), "
            "sum(value), max(filed), any(holder_name) FROM institutional_holdings FINAL "
            f"WHERE period_end = '{p}' AND shares > 0 GROUP BY holder_cik, period_end, cusip",
            parameters={"raw": list(renamed) or [""], "live": list(renamed.values()) or [""]}))
    return sorted(todo)


def archives(data_dir=None) -> list[Path]:
    root = Path(data_dir or os.environ.get("DATA_DIR", "./data"))
    return sorted((root / "bronze" / "sec" / "13f_bulk" / "history").glob("*_form13f.zip"))


def main(argv: list[str]) -> int:  # pragma: no cover - operator entry point
    from src.cli import _ch_client
    from src.db import pg

    ch = _ch_client()
    if argv[:1] == ["backfill"]:
        with pg.connect() as c:
            cmap = pg.cusip_map(c)
        traded = traded_symbols(ch)
        cmap = {cusip: live_ticker(s, traded) for cusip, s in cmap.items()}
        for df in read_archives(archives(), cmap):
            print(df["period_end"][0], store(ch, df), flush=True)
        return 0
    print("quarters", [str(d) for d in sync(ch, None if "all" in argv else RECENT)])
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main(sys.argv[1:]))
