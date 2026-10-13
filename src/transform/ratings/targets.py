"""What happened next: the outcomes the ratings are fitted to (fit only).

Targets are outcomes, so they read periods by their end date, not by when
they were filed. The inputs (features.py) are the point-in-time half.

Distress has no filed label: `eightk_events` starts in 2025. A company is
distressed within 24 months of a date when any of these holds:
- it loses 80% of its value and stays there (its close at the end of the
  window, or its last, is <= 0.2x the close on the date): a crash that
  recovers is volatility, not distress;
- it stops trading inside the window (its last bar ever is in the window and
  more than 90 days before the data ends) at a close below half its close on
  the date, whereas a takeover usually closes at a premium;
- it is burning cash (TTM operating cash flow < 0 on the date), raises its
  share count by more than 25% in a year, and ends the window below half its
  price: a rescue raise. Without the fall, burning cash and issuing equity is
  how growth companies are financed (Snowflake, Unity);
- it is burning cash, its equity turns negative, and it ends below half.

The first fit's label counted any 80% trough and any halving; at 15-27% a year
it was a crash label, and the model learned that leverage lowers the risk.
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from src.transform.ratings.features import BALANCE_FIELDS, FLOW_FIELDS, Store, _latest, _ttm, roic_expr

DISTRESS_DAYS = 730


def growth_target(store: Store, as_of: date, lag: int) -> pl.DataFrame:
    v = store.facts.filter(pl.col("source") == "fs")
    now = _ttm(v, "revenue", as_of - timedelta(days=lag), "r0")
    nxt = _ttm(v, "revenue", as_of - timedelta(days=lag) + timedelta(days=365), "r1")
    j = now.join(nxt, on="symbol").filter(
        (pl.col("r0") > 0) & ((pl.col("r1_end") - pl.col("r0_end")).dt.total_days().is_between(300, 430)))
    return j.select("symbol", (pl.col("r1") / pl.col("r0") - 1).clip(-0.5, 1.0).alias("y_growth"))


def _pct(df: pl.DataFrame, col: str) -> pl.Expr:
    return (pl.col(col).rank("average") / pl.col(col).count()).alias(f"{col}_pct")


def _annual_wide(f: pl.DataFrame) -> pl.DataFrame:
    """Annual statement facts, one row per (symbol, fiscal year end); flows
    carry the `_t` suffix roic_expr expects, every field present."""
    a = f.filter((pl.col("source") == "fs") & (pl.col("period_type") == "annual"))
    if a.is_empty():
        a = pl.DataFrame(schema={"symbol": pl.Utf8, "dt": pl.Date})
    else:
        a = a.pivot(on="metric", index=["symbol", "dt"], values="value", aggregate_function="last")
    for m in FLOW_FIELDS + BALANCE_FIELDS:
        if m not in a.columns:
            a = a.with_columns(pl.lit(None, dtype=pl.Float64).alias(m))
    return a.rename({m: f"{m}_t" for m in FLOW_FIELDS}).with_columns(
        *(pl.col("dt").alias(f"{m}_t_end") for m in FLOW_FIELDS))  # one fiscal year: every flow covers it


def quality_target(store: Store, as_of: date, universe_syms: list[str]) -> pl.DataFrame:
    """ROIC is the ratings' own (features.roic_expr) on each filed fiscal year,
    not findata's roic metric, which is NaN for most filers."""
    end = as_of + timedelta(days=3 * 365)
    f = store.facts.filter(pl.col("symbol").is_in(universe_syms) & (pl.col("dt") > as_of) & (pl.col("dt") <= end))
    a = _annual_wide(f).with_columns(
        roic_expr().alias("roic"),
        pl.when(pl.col("total_assets") > 0)
        .then(pl.coalesce(pl.col("gross_profit_t"), pl.col("revenue_t") - pl.col("cost_of_revenue_t"))
              / pl.col("total_assets")).alias("gpa"))
    j = a.group_by("symbol").agg(pl.col("roic").mean(), pl.col("gpa").mean())
    j = j.with_columns(_pct(j, "roic"), _pct(j, "gpa"))
    return j.select("symbol", pl.mean_horizontal("roic_pct", "gpa_pct").alias("y_quality")).drop_nulls()


def distress_target(store: Store, as_of: date, data_end: date) -> pl.DataFrame:
    end = as_of + timedelta(days=DISTRESS_DAYS)
    if end > data_end:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "y_distress": pl.Int8})
    p = store.prices
    p0 = (p.filter((pl.col("wk") <= as_of) & (pl.col("wk") > as_of - timedelta(days=10)))
          .sort("wk").group_by("symbol").agg(pl.col("adj").last().alias("p0")))
    fwd = (p.filter((pl.col("wk") > as_of) & (pl.col("wk") <= end)).sort("wk").group_by("symbol")
           .agg(pl.col("adj").min().alias("pmin"), pl.col("adj").last().alias("plast")))
    last_ever = p.group_by("symbol").agg(pl.col("wk").max().alias("wlast"))
    j = p0.join(fwd, on="symbol", how="left").join(last_ever, on="symbol", how="left")
    stopped = (pl.col("wlast") <= end) & ((pl.lit(data_end) - pl.col("wlast")).dt.total_days() > 90)
    collapse = pl.col("plast") <= 0.2 * pl.col("p0")
    failed_stop = stopped & (pl.coalesce(pl.col("plast"), pl.lit(0.0)) < 0.5 * pl.col("p0"))
    v = store.facts
    burn = _ttm(v.filter(pl.col("dt") <= as_of), "operating_cash_flow", as_of, "ocf").filter(pl.col("ocf") < 0)
    later = v.filter((pl.col("dt") > as_of) & (pl.col("dt") <= end))
    dil = later.filter((pl.col("metric") == "share_count_growth") & (pl.col("value") > 25)).select("symbol").unique()
    eq0 = _latest(v.filter(pl.col("source") == "fs"), ["stockholders_equity"], as_of)
    neg = later.filter((pl.col("metric") == "stockholders_equity") & (pl.col("value") < 0)).select("symbol").unique()
    eq_flip = eq0.filter(pl.col("stockholders_equity") > 0).join(neg, on="symbol").select("symbol")
    rescue = pl.concat([dil, eq_flip]).unique().join(burn.select("symbol"), on="symbol")
    halved = pl.col("plast") <= 0.5 * pl.col("p0")
    out = j.with_columns((collapse.fill_null(False) | failed_stop.fill_null(False)
                          | (pl.col("symbol").is_in(rescue["symbol"].implode()) & halved).fill_null(False))
                         .cast(pl.Int8).alias("y_distress"))
    return out.select("symbol", "y_distress")


def excess_return(store: Store, as_of: date, years: int, universe_syms: list[str]) -> pl.DataFrame:
    end = as_of + timedelta(days=365 * years)
    p = store.prices.filter(pl.col("symbol").is_in(universe_syms))
    at = lambda d, n: (p.filter((pl.col("wk") <= d) & (pl.col("wk") > d - timedelta(days=10)))  # noqa: E731
                       .sort("wk").group_by("symbol").agg(pl.col("adj").last().alias(n)))
    j = at(as_of, "a").join(at(end, "b"), on="symbol").with_columns((pl.col("b") / pl.col("a") - 1).alias("r"))
    if j.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "y_ret": pl.Float64})
    lo, hi = j["r"].quantile(0.01), j["r"].quantile(0.99)
    j = j.with_columns(pl.col("r").clip(lo, hi))
    return j.select("symbol", (pl.col("r") - pl.col("r").mean()).alias("y_ret"))
