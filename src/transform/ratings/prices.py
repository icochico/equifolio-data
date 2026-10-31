"""The ratings' resellable monthly prices (spec §12).

The ratings may not read vendor prices, so every market input comes from one
close per company per month end, built the same way for the fit and the daily
job, from free sources that may be resold:

1. IEX HIST: IEX's last trade of the month (redistributable with attribution;
   twelve months online, backfilled);
2. SEC fails-to-deliver: the price of the fail nearest the month end, within
   ten days (public domain, 2004 on; it prints the prior day's close);
3. the 13F quarter-end mark (`price_marks`, derived from filings).

Prices are as traded. A split shows as a fall by the split ratio in a month the
company did not lose value; it is recognised only when something else says so
(corporate_actions, or a filed share count up by the same ratio) and then taken
out of the return. An unconfirmed halving is a real fall.
"""
from __future__ import annotations

import math
from datetime import date, timedelta

import polars as pl

MONTHLY_SCHEMA = {"symbol": pl.Utf8, "mo": pl.Date, "px": pl.Float64, "src": pl.Utf8}
#: The price on a date is the latest month end within this many days.
MAX_AGE_DAYS = 45
#: Months of returns a year's return and volatility need.
MIN_MONTHS = 9
ATTRIBUTION = ("Prices: IEX Historical Data (data provided for free by IEX; "
               "https://www.iex.io/legal/hist-data-terms), SEC fails-to-deliver data, 13F filings.")


def _snap(r: pl.Expr, tol: float = 0.04) -> pl.Expr:
    """A ratio to the split ratio it must be (k or 1/k, 3:2, 2:3), else null."""
    up, dn = r.round(), (1 / r).round()
    return (pl.when((r - 1).abs() < min(tol, 0.03)).then(1.0)
            .when((up >= 2) & ((r / up - 1).abs() < tol)).then(up)
            .when((dn >= 2) & ((r * dn - 1).abs() < tol)).then(1 / dn)
            .when((r - 1.5).abs() < min(tol, 0.06)).then(1.5)
            .when((r - 2 / 3).abs() < min(tol, 0.04)).then(2 / 3))


def _with_src(m: pl.DataFrame) -> pl.DataFrame:
    return m if "src" in m.columns else m.with_columns(pl.lit(None, dtype=pl.Utf8).alias("src"))


def combine(iex: pl.DataFrame, ftd: pl.DataFrame, marks: pl.DataFrame) -> pl.DataFrame:
    """One close per (symbol, month end): IEX, else fails-to-deliver, else 13F."""
    parts = [f.select("symbol", "mo", "px").with_columns(pl.lit(src).alias("src"), pl.lit(rank).alias("_r"))
             for f, src, rank in ((iex, "iex", 0), (ftd, "ftd", 1), (marks, "13f", 2)) if f.height]
    if not parts:
        return pl.DataFrame(schema=MONTHLY_SCHEMA)
    return (pl.concat(parts, how="vertical_relaxed").filter(pl.col("px") > 0)
            .sort("_r").group_by("symbol", "mo", maintain_order=True).first()
            .select(list(MONTHLY_SCHEMA)).sort("symbol", "mo"))


JUMPS_SCHEMA = {"symbol": pl.Utf8, "dt": pl.Date, "ratio": pl.Float64}
IEX_MONTHS_SCHEMA = {"symbol": pl.Utf8, "mo": pl.Date}


def split_returns(monthly: pl.DataFrame, shares: pl.DataFrame, actions: pl.DataFrame,
                  jumps: pl.DataFrame | None = None, iex_months: pl.DataFrame | None = None) -> pl.DataFrame:
    """Each month's log return with confirmed splits taken out (`ret`, null on
    a symbol's first month) and the split applied that month (`split`, 1 if none).
    `shares` is (symbol, dt, shares) by period end; `actions` (symbol, dt, ratio).
    `jumps` are IEX day-over-day moves of a split's size (symbol, dt, ratio =
    previous close / close): a split is one overnight jump by the exact ratio,
    which a month of drift around it cannot hide. `iex_months` are the months
    IEX traded a symbol: such a month with no jump is a real move."""
    jumps = jumps if jumps is not None else pl.DataFrame(schema=JUMPS_SCHEMA)
    iex_months = iex_months if iex_months is not None else pl.DataFrame(schema=IEX_MONTHS_SCHEMA)
    m = (_with_src(monthly).sort("symbol", "mo").with_columns(
        pl.col("px").shift(1).over("symbol").alias("_p0"), pl.col("mo").shift(1).over("symbol").alias("_m0")))
    m = m.with_columns(_snap(pl.col("_p0") / pl.col("px"), tol=0.15).alias("_k"))
    cand = m.filter(pl.col("_k").is_not_null() & (pl.col("_k") != 1.0)).select("symbol", "mo", "_m0", "_k")
    ok = []
    if cand.height and actions.height:
        ok.append(cand.join(actions, on="symbol")
                  .filter((pl.col("dt") > pl.col("_m0")) & (pl.col("dt") <= pl.col("mo"))
                          & ((pl.col("ratio") / pl.col("_k") - 1).abs() < 0.1))
                  .select("symbol", "mo").unique())
    if cand.height and shares.height:
        s = shares.filter(pl.col("shares") > 0).sort("dt")
        before = (cand.join(s, on="symbol").filter(pl.col("dt") <= pl.col("_m0"))
                  .group_by("symbol", "mo").agg(pl.col("shares").last().alias("_b")))
        after = (cand.join(s, on="symbol").filter(pl.col("dt") > pl.col("_m0"))
                 .group_by("symbol", "mo").agg(pl.col("shares").first().alias("_a")))
        ok.append(cand.join(before, on=["symbol", "mo"]).join(after, on=["symbol", "mo"])
                  .filter(((pl.col("_a") / pl.col("_b")) / pl.col("_k") - 1).abs() < 0.15)
                  .select("symbol", "mo"))
    if cand.height and jumps.height:
        ok.append(cand.join(jumps, on="symbol")
                  .filter((pl.col("dt") > pl.col("_m0")) & (pl.col("dt") <= pl.col("mo"))
                          & ((pl.col("ratio") / pl.col("_k") - 1).abs() < 0.03))
                  .select("symbol", "mo").unique())
    confirmed = pl.concat(ok).unique().with_columns(pl.lit(True).alias("_ok")) if ok else \
        pl.DataFrame(schema={"symbol": pl.Utf8, "mo": pl.Date, "_ok": pl.Boolean})
    m = m.join(confirmed, on=["symbol", "mo"], how="left").with_columns(
        pl.when(pl.col("_ok").fill_null(False)).then(pl.col("_k")).otherwise(1.0).alias("split"))
    # A split-sized move after the latest filed share count is neither confirmed
    # nor refuted yet (APH's September 2026 split, before its 10-Q): pending. Its
    # return is left out, and market cap uses the close before it, until a filing says.
    last_count = (shares.filter(pl.col("shares") > 0).group_by("symbol").agg(pl.col("dt").max().alias("_last"))
                  if shares.height else pl.DataFrame(schema={"symbol": pl.Utf8, "_last": pl.Date}))
    seen = iex_months.select("symbol", "mo").unique().with_columns(pl.lit(True).alias("_iex"))
    m = m.join(last_count, on="symbol", how="left").join(seen, on=["symbol", "mo"], how="left").with_columns(
        (pl.col("_k").is_not_null() & (pl.col("_k") != 1.0) & ~pl.col("_ok").fill_null(False)
         & ~pl.col("_iex").fill_null(False)  # IEX traded it all month and saw no jump: real
         # with no share count on file there is nothing to wait for: the move is real
         & pl.col("_last").is_not_null() & (pl.col("mo") > pl.col("_last"))).fill_null(False).alias("pending"))
    return m.with_columns(
        pl.when(pl.col("pending")).then(None)
        .otherwise((pl.col("px") * pl.col("split") / pl.col("_p0")).log()).alias("ret")).select(
        "symbol", "mo", "px", "src", "ret", "split", "pending", pl.col("_p0").alias("prev_px"),
        pl.col("_m0").alias("prev_mo"))


def price_at(monthly: pl.DataFrame, as_of: date, max_age: int = MAX_AGE_DAYS) -> pl.DataFrame:
    """The latest month-end close on or before `as_of`, if under `max_age` days old."""
    return (_with_src(monthly).filter((pl.col("mo") <= as_of) & (pl.col("mo") > as_of - timedelta(days=max_age)))
            .sort("mo").group_by("symbol").agg(pl.col("px").last(), pl.col("mo").last(), pl.col("src").last()))


def market_returns(rets: pl.DataFrame) -> pl.DataFrame:
    """The median company's return each month (SPY's own price is vendor data)."""
    return (rets.filter(pl.col("ret").is_not_null()
                        & ((pl.col("mo") - pl.col("prev_mo")).dt.total_days() <= 35))
            .group_by("mo").agg(pl.col("ret").median().alias("mkt")))


def price_features(rets: pl.DataFrame, as_of: date, mkt: pl.DataFrame | None = None) -> pl.DataFrame:
    """A year of monthly returns: the log return against the median company and
    annualised volatility, for symbols with at least MIN_MONTHS of them."""
    w = rets.filter((pl.col("mo") <= as_of) & (pl.col("mo") > as_of - timedelta(days=365))
                    & pl.col("ret").is_not_null())
    mkt = market_returns(rets) if mkt is None else mkt
    w = w.join(mkt, on="mo", how="left")
    return (w.group_by("symbol").agg((pl.col("ret") - pl.col("mkt").fill_null(0)).sum().alias("exret_1y"),
                                     (pl.col("ret").std() * math.sqrt(12)).alias("sigma_1y"),
                                     pl.len().alias("_n"))
            .filter(pl.col("_n") >= MIN_MONTHS).select("symbol", "exret_1y", "sigma_1y"))


#: Returns a momentum window needs, of the eleven from a year back to a month back.
MIN_MOMENTUM_MONTHS = 8
MOMENTUM_SCHEMA = {"symbol": pl.Utf8, "mom_12_1": pl.Float64, "ret_6m": pl.Float64,
                   "sigma_12m": pl.Float64, "mom_risk_adj": pl.Float64, "high_dist": pl.Float64}


def momentum_features(rets: pl.DataFrame, as_of: date, mkt: pl.DataFrame | None = None) -> pl.DataFrame:
    """The Momentum rating's inputs, as of each symbol's latest month end on or
    before `as_of` (within MAX_AGE_DAYS), from the split-free monthly returns:

    - `mom_12_1`: excess log return from twelve months back to one month back,
      the latest month skipped (it tends to reverse); null under
      MIN_MOMENTUM_MONTHS returns;
    - `ret_6m`: the six latest months' excess log return, latest included (what
      the pentagon's old Momentum ranked by);
    - `sigma_12m`, `mom_risk_adj`: annualised volatility of the year's returns,
      and `mom_12_1` per unit of it;
    - `high_dist`: the log distance below the highest month-end close of the
      year, on the split-free index, so a split is never a fall from the high.

    Excess is against the median company's return that month; a return spanning
    a gap in the series (over 35 days) is left out of the excess sums."""
    mkt = market_returns(rets) if mkt is None else mkt
    mi = (pl.col("mo").dt.year().cast(pl.Int32) * 12 + pl.col("mo").dt.month().cast(pl.Int32))
    r = (rets.filter(pl.col("mo") <= as_of).sort("symbol", "mo")
         .with_columns(mi.alias("_mi"),
                       pl.col("ret").fill_null(0.0).cum_sum().over("symbol").alias("_idx")))
    anchor = (r.filter(pl.col("mo") > as_of - timedelta(days=MAX_AGE_DAYS))
              .group_by("symbol").agg(pl.col("_mi").max().alias("_a")))
    r = r.join(anchor, on="symbol").filter(pl.col("_mi") > pl.col("_a") - 12)
    one_month = (pl.col("mo") - pl.col("prev_mo")).dt.total_days() <= 35
    x = (r.join(mkt, on="mo", how="left")
         .with_columns(pl.when(pl.col("ret").is_not_null() & one_month)
                       .then(pl.col("ret") - pl.col("mkt").fill_null(0.0)).alias("_ex")))
    skip = pl.col("_mi") < pl.col("_a")
    six = pl.col("_mi") > pl.col("_a") - 6
    out = x.group_by("symbol").agg(
        pl.col("_ex").filter(skip).sum().alias("mom_12_1"),
        pl.col("_ex").filter(skip).count().alias("_n"),
        pl.col("_ex").filter(six).sum().alias("ret_6m"),
        pl.col("_ex").filter(six).count().alias("_n6"),
        (pl.col("ret").filter(one_month).std() * math.sqrt(12)).alias("sigma_12m"),
        (pl.col("_idx").filter(pl.col("_mi") == pl.col("_a")).last() - pl.col("_idx").max()).alias("high_dist"))
    ok = pl.col("_n") >= MIN_MOMENTUM_MONTHS
    return out.with_columns(
        pl.when(ok).then(pl.col("mom_12_1")).alias("mom_12_1"),
        pl.when(pl.col("_n6") >= 4).then(pl.col("ret_6m")).alias("ret_6m"),
        pl.when(ok).then(pl.col("high_dist")).alias("high_dist"),
    ).with_columns(
        pl.when(pl.col("sigma_12m") > 1e-9).then(pl.col("mom_12_1") / pl.col("sigma_12m")).alias("mom_risk_adj"),
    ).select(list(MOMENTUM_SCHEMA))


#: IEX bars and fails keyed by ticker, from each ticker's current security on
#: (`ticker_epochs`): SPCX's bars before June 2026 are the Tuttle SPAC ETF's,
#: and a return across the join read +536%. A ticker that never changed hands
#: has no epoch row and keeps every bar (the join's default date is 1970).
_EPOCH = "LEFT JOIN (SELECT symbol, since - 7 AS start FROM ticker_epochs FINAL) AS e ON e.symbol = "
_IEX = ("(SELECT b.symbol AS symbol, b.dt AS dt, b.close AS close FROM eod_bars_iex AS b FINAL "
        + _EPOCH + "b.symbol WHERE b.dt >= e.start)")
_FAILS = ("(SELECT f.symbol AS symbol, f.settlement_date AS settlement_date, f.price AS price "
          "FROM fails_to_deliver AS f " + _EPOCH + "f.symbol WHERE f.settlement_date >= e.start)")


def load_jumps(ch, since: date) -> tuple[pl.DataFrame, pl.DataFrame]:  # pragma: no cover - db
    """IEX overnight moves of at least 1.7x either way, and the months IEX traded each symbol."""
    j = pl.from_arrow(ch.query_arrow(
        "SELECT symbol, dt, prev / close AS ratio FROM ("
        " SELECT symbol, dt, close, lagInFrame(close) OVER (PARTITION BY symbol ORDER BY dt) AS prev"
        " FROM " + _IEX + " WHERE dt >= {s:Date} AND close > 0)"
        " WHERE prev > 0 AND (prev / close >= 1.7 OR prev / close <= 1 / 1.7)", parameters={"s": since}))
    mo = pl.from_arrow(ch.query_arrow(
        "SELECT symbol, toLastDayOfMonth(dt) AS mo FROM " + _IEX + " WHERE dt >= {s:Date} "
        "GROUP BY symbol, mo HAVING count() >= 15", parameters={"s": since}))
    cast = lambda f, sch: f.with_columns(*(pl.col(c).cast(t) for c, t in sch.items()))  # noqa: E731
    return cast(j, JUMPS_SCHEMA), cast(mo, IEX_MONTHS_SCHEMA)


def load_monthly(ch, since: date) -> pl.DataFrame:  # pragma: no cover - db
    """The three sources as month-end closes, combined."""
    def frame(sql: str) -> pl.DataFrame:
        return pl.from_arrow(ch.query_arrow(sql, parameters={"s": since})).with_columns(
            pl.col("symbol").cast(pl.Utf8), pl.col("mo").cast(pl.Date), pl.col("px").cast(pl.Float64))
    iex = frame("SELECT symbol, toLastDayOfMonth(dt) AS mo, argMax(close, dt) AS px FROM " + _IEX + " "
                "WHERE dt >= {s:Date} AND close > 0 GROUP BY symbol, mo "
                "HAVING dateDiff('day', max(dt), toLastDayOfMonth(max(dt))) <= 7")
    # A fail settling on day s prints the close of the trading day before it:
    # a Monday's prints Friday's (SpaceX's Monday 3 August fail is its $108.37
    # of Friday 31 July, read as Sunday's and so as August's before).
    ftd = frame("SELECT symbol, mo, argMin(px, dist) AS px FROM ("
                " SELECT symbol, d, px,"
                "  if(toDayOfMonth(d) >= 16, toLastDayOfMonth(d), toLastDayOfMonth(d - toDayOfMonth(d))) AS mo,"
                "  abs(dateDiff('day', d, mo)) AS dist"
                " FROM (SELECT symbol, if(toDayOfWeek(settlement_date) = 1, settlement_date - 3,"
                " settlement_date - 1) AS d, any(price) AS px FROM " + _FAILS
                + "       WHERE settlement_date >= {s:Date} AND price > 0 GROUP BY symbol, d))"
                " WHERE dist <= 10 GROUP BY symbol, mo")
    marks = frame("SELECT symbol, toLastDayOfMonth(dt) AS mo, argMax(close, dt) AS px FROM price_marks FINAL "
                  "WHERE dt >= {s:Date} AND close > 0 "
                  "AND dateDiff('day', dt, toLastDayOfMonth(dt)) <= 10 GROUP BY symbol, mo")
    return combine(iex, ftd, marks)
