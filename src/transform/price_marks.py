"""Quarter-end closing prices derived from 13F filings.

No free source licenses US equity EOD for redistribution, which looked like a
hard floor on what this platform can sell: every valuation metric needs a price.
But a 13F holding reports a market value *and* a share count for the same
quarter-end, so `value / shares` is that filer's own arithmetic on the closing
price. Thousands of filers do it independently for the same security, and the
median across them recovers the close exactly — a median error of 0.0000% and a
p95 of 0.0026% over 8,200 validated symbol-quarters.

The result is public domain, because 13F filings are, which makes it the only
redistributable US equity price data available to us.

Two properties worth being deliberate about:

* **Periodic, not daily.** 13F gives fiscal quarter ends and N-PORT gives month
  ends, since funds report monthly. Enough for valuation ratios, which are
  fundamentals-paced anyway; not enough for moving averages, RSI or a price
  chart.
* **As traded, never split-adjusted.** A vendor's `close` column is adjusted
  backwards through later splits — Amazon's 2021 quarter-end reads as $166 in an
  adjusted series and $3,334 as it actually traded. Pairing an adjusted price
  with an as-reported share count gives a P/E nobody could have observed. These
  marks are what the market printed on the day.

CLI:  python -m src.transform.price_marks
"""
from __future__ import annotations

import glob
import os
from functools import partial

#: Minimum filers before a median is trusted. Below this the estimator is still
#: usually right but its tail is not: at 1-2 filers one mistaken filing is the
#: answer, while at 20+ the p95 error is 0.1% and at 100+ it is zero.
MIN_FILERS = 20

#: Maximum interquartile spread, relative to the median, for filers to count as
#: agreeing. Filers computing the same close from the same figures land on the
#: same number; a wide spread means they are not all reporting the same thing
#: (mixed units, or a security whose "shares" are not shares) and the median is
#: not a price. Rejecting is right — a wrong price silently corrupts every
#: valuation metric downstream.
MAX_SPREAD = 0.01

#: Where a mark's observations came from. 13F gives fiscal quarter ends; N-PORT
#: gives month ends, because funds report monthly — roughly tripling the density
#: of the series on identical arithmetic.
SOURCE_13F = "sec_13f"
SOURCE_NPORT = "sec_nport"
#: The SEC fails-to-deliver file prints the prior trading day's close for every
#: security with fails outstanding — most listed stocks, several times a month.
#: Public domain like the others, and far denser: with only quarter ends,
#: every market value findata served was up to three months old, and a
#: company listed since the last quarter end (Cerebras, SpaceX) had none.
SOURCE_FTD = "sec_ftd"
#: Which source wins when two mark the same day: many filers over few.
_SOURCE_RANK = {SOURCE_13F: 0, SOURCE_NPORT: 1, SOURCE_FTD: 2}


#: The most rows `marks_by_quarter` and `ftd_marks_by_symbol` collect at once.
CHUNK_ROWS = 3_000_000


def _ftd_mark_date():
    """The day a fails row's PRICE closed: the weekday before settlement."""
    import polars as pl

    d = pl.col("settlement_date").str.to_date(strict=False)
    return (pl.when(d.dt.weekday() == 1).then(d - pl.duration(days=3))
            .otherwise(d - pl.duration(days=1)))


def _ftd_priced(df):
    import polars as pl

    return df.filter((pl.col("price") > 0) & (pl.col("symbol") != ""))


def ftd_marks(df, horizon=None):
    """Closing prices from fails-to-deliver rows: one per symbol and day.

    PRICE is the close of the trading day BEFORE the settlement date (checked
    against vendor closes in both the T+2 and T+1 eras), so the mark is dated
    the prior weekday. Several CUSIPs can share a symbol and day; their median
    is taken. Non-positive prices are placeholders, not prices. `horizon`, the
    newest mark date, is taken from `df` unless given (`ftd_marks_by_symbol`).
    """
    import polars as pl

    daily = (
        _ftd_priced(df)
        .with_columns(_ftd_mark_date().alias("dt"))
        .drop_nulls("dt")
        .group_by(["symbol", "dt"])
        .agg(pl.col("price").median().alias("close"), pl.len().cast(pl.UInt32).alias("filers"))
    )
    # One mark a month — the last — plus the newest. The valuation metrics are
    # computed at every mark, and a mark every few days turned 26,000 market
    # values into millions for no gain: a month-end series and today's value
    # are what is read.
    # Months only for the last two years: before that the quarterly 13F
    # series is history enough, and ten years of monthly marks would put
    # millions of rows into every valuation metric.
    if horizon is None:
        horizon = daily.select(pl.col("dt").max()).item()
    cutoff = horizon.replace(year=horizon.year - 2, day=min(horizon.day, 28)) if horizon else None
    last_of_month = (
        daily.filter(pl.col("dt") >= cutoff) if cutoff else daily
    ).with_columns(pl.col("dt").dt.truncate("1mo").alias("_m")).sort("dt").group_by(["symbol", "_m"]).last().drop("_m")
    newest = daily.sort("dt").group_by("symbol").last()
    return (
        pl.concat([last_of_month, newest]).unique(subset=["symbol", "dt"])
        .with_columns(pl.lit(0.0).alias("spread"), pl.lit(SOURCE_FTD).alias("source"))
        .select(["symbol", "dt", "close", "filers", "spread", "source"])
    )


def ftd_marks_by_symbol(lf, chunk_rows: int = CHUNK_ROWS):
    """`ftd_marks` over a lazy scan of the fails file, a slice of symbols at a
    time, with the one figure shared across symbols, the newest mark date,
    taken from the whole file first. 29M rows by November 2026: the daily
    median does not stream, and over the whole file it was killed at 4 GB.
    """
    import polars as pl

    n = lf.select(pl.len()).collect(engine="streaming").item()
    k = max(1, -(-n // chunk_rows))
    horizon = (_ftd_priced(lf).select(_ftd_mark_date().max())
               .collect(engine="streaming").item())
    parts = [ftd_marks(lf.filter(pl.col("symbol").hash() % k == i).collect(engine="streaming"),
                       horizon=horizon)
             for i in range(k)]
    return pl.concat(parts)


def derive_marks(df, min_filers: int = MIN_FILERS, max_spread: float = MAX_SPREAD,
                 source: str = SOURCE_13F):
    """Holdings rows → one price mark per (symbol, date).

    Works on any frame carrying `symbol`, `period_end`, `shares` and `value`,
    because 13F and N-PORT report the same two numbers about the same securities:
    a market value and a share count as of one date. Pure over a polars frame,
    eager or lazy (`marks_by_quarter`).
    Rows without both a positive value and a positive share count carry no price
    and are dropped before the median is taken.
    """
    import polars as pl

    priced = df.filter(
        (pl.col("value") > 0) & (pl.col("shares") > 0) & (pl.col("symbol") != "")
    ).with_columns((pl.col("value") / pl.col("shares")).alias("px"))

    marks = priced.group_by(["symbol", "period_end"]).agg(
        pl.col("px").median().alias("close"),
        pl.col("px").quantile(0.25).alias("q1"),
        pl.col("px").quantile(0.75).alias("q3"),
        pl.len().alias("filers"),
    )

    return (
        marks.filter(pl.col("close") > 0)
        .with_columns(((pl.col("q3") - pl.col("q1")) / pl.col("close")).alias("spread"))
        .filter((pl.col("filers") >= min_filers) & (pl.col("spread") <= max_spread))
        .select(
            pl.col("symbol"),
            pl.col("period_end").alias("dt"),
            pl.col("close").round(4),
            pl.col("filers").cast(pl.Int64),
            pl.col("spread").round(6),
            pl.lit(source).alias("source"),
        )
        .sort(["symbol", "dt"])
    )


def marks_by_quarter(lf, min_filers: int = MIN_FILERS, max_spread: float = MAX_SPREAD,
                     source: str = SOURCE_13F, chunk_rows: int = CHUNK_ROWS,
                     holding: list[str] | None = None, latest: str | None = None):
    """`derive_marks` over a lazy holdings scan, a slice at a time.

    The same marks as over the whole frame: each is one symbol at one quarter
    end, so a slice of whole (symbol, quarter) groups changes nothing. A quarter
    is one slice, or, past `chunk_rows`, several by a hash of the symbol.
    Collected whole, the 13F silver (58M rows by November 2026, two bulk
    quarters of ~21M each) took 6.3 GB, and the weekly build was killed by the
    scheduler's 4 GB limit; one 21M-row quarter alone peaked at 3.7 GB in the
    container.

    `holding` names the columns that identify one holding beside the symbol
    and quarter: each is counted once, at its `latest` filing. Daily and
    backfill partitions repeat the same rows, 57.9M of them for 13.4M holdings
    in November 2026, and every filer counted about four times over.
    """
    import polars as pl

    # Read through the streaming engine: in the container's polars (1.44) even
    # counting rows per quarter over 1,152 files took 3.8 GB in-memory, 0.4
    # streamed. Only a slice already cut to `chunk_rows` is collected whole.
    sizes = lf.group_by("period_end").len().sort("period_end").collect(engine="streaming")
    parts = []
    for pe, n in sizes.iter_rows():
        quarter = lf.filter(pl.col("period_end") == pe)
        k = -(-n // chunk_rows)
        slices = ([quarter] if k <= 1 else
                  [quarter.filter(pl.col("symbol").hash() % k == i) for i in range(k)])
        if holding:
            key = [*holding, "symbol", "period_end"]
            slices = [(q.sort(latest) if latest else q).unique(key, keep="last") for q in slices]
        parts += [derive_marks(q.collect(engine="streaming"), min_filers, max_spread, source)
                  for q in slices]
    if not parts:
        return derive_marks(lf.head(0).collect(), min_filers, max_spread, source)
    return pl.concat(parts).sort(["symbol", "dt"])


def build(data_dir: str | None = None, as_of: str | None = None,
          min_filers: int = MIN_FILERS) -> int:  # pragma: no cover - reads the lake
    """Derive marks from the 13F silver and write them to silver. Returns rows."""
    from datetime import UTC, datetime
    from pathlib import Path

    import polars as pl

    data_dir = data_dir or os.environ.get("DATA_DIR", "./data")
    as_of = as_of or datetime.now(UTC).date().isoformat()

    frames = []
    # Silver gains columns over time (etf_holdings' asset_cat, October 2026),
    # and a scan over old and new partitions fails on the first file with one
    # it did not expect: every weekly build failed from 11 October, and every
    # price-derived metric stopped at the last marks, 28 August. Only the
    # columns selected below are read.
    scan = partial(pl.scan_parquet, extra_columns="ignore", missing_columns="insert")

    holdings = sorted(glob.glob(
        os.path.join(data_dir, "silver", "institutional_holdings", "dt=*", "*.parquet")))
    if holdings:
        frames.append(marks_by_quarter(
            scan(holdings).select(["holder_cik", "cusip", "filed", "symbol", "period_end",
                                   "shares", "value"]),
            min_filers=min_filers, source=SOURCE_13F,
            holding=["holder_cik", "cusip"], latest="filed"))

    funds = sorted(glob.glob(
        os.path.join(data_dir, "silver", "etf_holdings", "dt=*", "*.parquet")))
    if funds:
        frames.append(marks_by_quarter(
            scan(funds)
              .select(["fund_series_id", "holding_cusip", pl.col("holding_ticker").alias("symbol"),
                       "period_end", "shares", "value"])
              .filter(pl.col("symbol") != ""),
            min_filers=min_filers, source=SOURCE_NPORT,
            holding=["fund_series_id", "holding_cusip"]))

    fails = sorted(glob.glob(os.path.join(data_dir, "silver", "ftd", "dt=*", "*.parquet")))
    if fails:
        frames.append(ftd_marks_by_symbol(
            scan(fails).select(["symbol", "settlement_date", "price"])))

    if not frames:
        return 0
    frames = [f.with_columns(pl.col("dt").cast(pl.Date), pl.col("filers").cast(pl.UInt32),
                             pl.col("close").cast(pl.Float64), pl.col("spread").cast(pl.Float64))
              for f in frames]
    # A reused ticker's fails marks from the security that held it before: the
    # Tuttle SPAC ETF's $22 under SPCX made SpaceX's one-week return +536%.
    # Only the fails file is keyed by ticker; 13F and N-PORT rows are resolved
    # by CUSIP to the current security, so theirs is its own history (Abacus's
    # quarter ends before it took ABX from Barrick).
    from src.transform import ticker_epochs

    since = ticker_epochs.from_silver(data_dir)
    frames = [ticker_epochs.drop_before(f, since) if f.height and f["source"][0] == SOURCE_FTD else f
              for f in frames]
    marks = pl.concat(frames, how="diagonal_relaxed")
    # A day marked by several sources keeps the one with the most observers:
    # 13F (thousands of filers), then N-PORT (dozens of funds), then the
    # fails file, which supplies the days between.
    marks = (
        marks.with_columns(pl.col("source").replace_strict(_SOURCE_RANK, default=9).alias("_rank"))
        .sort(["symbol", "dt", "_rank"])
        .unique(subset=["symbol", "dt"], keep="first")
        .drop("_rank")
        .sort(["symbol", "dt"])
    )

    out = Path(data_dir) / "silver" / "price_marks" / f"dt={as_of}" / "data.parquet"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_suffix(".parquet.tmp")
    marks.write_parquet(tmp)
    os.replace(tmp, out)
    return len(marks)


if __name__ == "__main__":  # pragma: no cover - operator entry point
    print(f"price marks -> silver: {build()}")
