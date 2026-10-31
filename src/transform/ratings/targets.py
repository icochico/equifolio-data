"""What happened next: the outcomes the ratings are fitted to (fit only).

Targets are outcomes, so they read periods by their end date, not by when
they were filed. The inputs (features.py) are the point-in-time half.

Distress has no filed label: `eightk_events` starts in 2025. A company is
distressed within 24 months of a date when any of these holds:
- it loses 80% of its value and stays there (still priced near the end of
  the window at <= 0.2x its price on the date): a crash that recovers is
  volatility, not distress;
- it stops filing (it was filing around the date, and its last 10-Q or 10-K
  is at least 270 days before the window ends) with its last price below
  half its price on the date, whereas a takeover usually closes at a premium.
  A company that stops filing with no price on file is not called either way;
- it is burning cash (TTM operating cash flow < 0 on the date), raises its
  share count by more than 25% in a year, and ends the window below half its
  price: a rescue raise. Without the fall, burning cash and issuing equity is
  how growth companies are financed (Snowflake, Unity);
- it is burning cash, its equity turns negative, and it ends below half.

Prices are the resellable monthly series (prices.py), as a split-free index;
no vendor price is read (spec §12). The first fit's label counted any 80%
trough and any halving; at 15-27% a year it was a crash label, and the model
learned that leverage lowers the risk.
"""
from __future__ import annotations

from datetime import date, timedelta

import polars as pl

from src.transform.ratings.features import BALANCE_FIELDS, FLOW_FIELDS, Store, _latest, _ttm, roic_expr

DISTRESS_DAYS = 730


def _growth(v: pl.DataFrame, metric: str, as_of: date, lag: int) -> pl.DataFrame:
    now = _ttm(v, metric, as_of - timedelta(days=lag), "r0")
    nxt = _ttm(v, metric, as_of - timedelta(days=lag) + timedelta(days=365), "r1")
    j = now.join(nxt, on="symbol").filter(
        (pl.col("r0") > 0) & ((pl.col("r1_end") - pl.col("r0_end")).dt.total_days().is_between(300, 430)))
    return j.select("symbol", (pl.col("r1") / pl.col("r0") - 1).clip(-0.5, 1.0).alias("y_growth"))


def growth_target(store: Store, as_of: date, lag: int) -> pl.DataFrame:
    """Next-year revenue growth; for an insurer, premium growth (gross written,
    else net earned), as its inputs are: its revenue moves with reinsurance."""
    v = store.facts.filter(pl.col("source") == "fs")
    insurers = [s for s, c in store.sic.items() if (c or "").startswith("63")]
    rev = _growth(v, "revenue", as_of, lag)
    prem = pl.concat([_growth(v.filter(pl.col("symbol").is_in(insurers)), m, as_of, lag).with_columns(pl.lit(r).alias("_r"))
                      for r, m in enumerate(("premiums_written_gross", "premiums_earned_net"))])
    prem = prem.sort("_r").group_by("symbol", maintain_order=True).first().drop("_r")
    return pl.concat([prem, rev.join(prem.select("symbol"), on="symbol", how="anti")])


def quality_target_insurer(store: Store, as_of: date, insurer_syms: list[str]) -> pl.DataFrame:
    """An insurer's mean return on equity over the fiscal years ending in the
    next three, as a percentile among insurers: gross profit and ROIC do not
    describe an insurer, and ROE is how it is judged."""
    end = as_of + timedelta(days=3 * 365)
    a = (store.facts.filter((pl.col("source") == "fs") & (pl.col("period_type") == "annual")
                            & pl.col("symbol").is_in(insurer_syms) & (pl.col("dt") > as_of) & (pl.col("dt") <= end)
                            & pl.col("metric").is_in(["net_income", "stockholders_equity"])))
    if a.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "y_quality_ins": pl.Float64})
    w = a.pivot(on="metric", index=["symbol", "dt"], values="value", aggregate_function="last")
    if not {"net_income", "stockholders_equity"} <= set(w.columns):
        return pl.DataFrame(schema={"symbol": pl.Utf8, "y_quality_ins": pl.Float64})
    r = (w.filter(pl.col("stockholders_equity") > 0)
         .group_by("symbol").agg((pl.col("net_income") / pl.col("stockholders_equity")).mean().alias("roe")))
    return r.select("symbol", (pl.col("roe").rank("average") / pl.col("roe").count()).alias("y_quality_ins"))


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


def _index(store: Store) -> pl.DataFrame:
    """A split-free price index per symbol and month, from the resellable series."""
    rets, _ = store.returns()
    return (rets.sort("symbol", "mo")
            .with_columns(pl.col("ret").fill_null(0.0).cum_sum().over("symbol").exp().alias("idx"))
            .select("symbol", "mo", "idx"))


def _idx_at(ix: pl.DataFrame, d: date, name: str, max_age: int | None = 45) -> pl.DataFrame:
    w = ix.filter(pl.col("mo") <= d)
    if max_age is not None:
        w = w.filter(pl.col("mo") > d - timedelta(days=max_age))
    return w.sort("mo").group_by("symbol").agg(pl.col("idx").last().alias(name), pl.col("mo").last().alias(f"{name}_mo"))


#: A company has stopped filing when its last filing is this many days before the window ends.
STOP_DAYS = 270


def distress_target(store: Store, as_of: date, data_end: date) -> pl.DataFrame:
    end = as_of + timedelta(days=DISTRESS_DAYS)
    if end > data_end:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "y_distress": pl.Int8})
    ix = _index(store)
    j = (_idx_at(ix, as_of, "p0").join(_idx_at(ix, end, "plast", max_age=None), on="symbol", how="left"))
    fs = store.facts.filter(pl.col("source") == "fs")
    last_filed = fs.group_by("symbol").agg(pl.col("known").max().alias("last_filed"))
    j = j.join(last_filed, on="symbol", how="left")
    # Still priced near the end of the window, or not.
    priced = (pl.lit(end) - pl.col("plast_mo")).dt.total_days() <= 62
    # Filing around the date, then silent from at least STOP_DAYS before the window ends:
    # a failure or a takeover, told apart by the last price.
    stopped = ((pl.col("last_filed") > pl.lit(as_of) - pl.duration(days=200))
               & (pl.col("last_filed") <= pl.lit(end) - pl.duration(days=STOP_DAYS))
               & ((pl.lit(data_end) - pl.col("last_filed")).dt.total_days() > STOP_DAYS))
    collapse = priced & (pl.col("plast") <= 0.2 * pl.col("p0"))
    failed_stop = stopped & (pl.col("plast") < 0.5 * pl.col("p0"))
    v = store.facts
    burn = _ttm(v.filter(pl.col("dt") <= as_of), "operating_cash_flow", as_of, "ocf").filter(pl.col("ocf") < 0)
    later = v.filter((pl.col("dt") > as_of) & (pl.col("dt") <= end))
    dil = later.filter((pl.col("metric") == "share_count_growth") & (pl.col("value") > 25)).select("symbol").unique()
    eq0 = _latest(fs, ["stockholders_equity"], as_of)
    neg = later.filter((pl.col("metric") == "stockholders_equity") & (pl.col("value") < 0)).select("symbol").unique()
    eq_flip = eq0.filter(pl.col("stockholders_equity") > 0).join(neg, on="symbol").select("symbol")
    rescue = pl.concat([dil, eq_flip]).unique().join(burn.select("symbol"), on="symbol")
    halved = priced & (pl.col("plast") <= 0.5 * pl.col("p0"))
    out = j.with_columns((collapse.fill_null(False) | failed_stop.fill_null(False)
                          | (pl.col("symbol").is_in(rescue["symbol"].implode()) & halved).fill_null(False))
                         .cast(pl.Int8).alias("y_distress"))
    return out.select("symbol", "y_distress")


def excess_return(store: Store, as_of: date, years: int, universe_syms: list[str]) -> pl.DataFrame:
    end = as_of + timedelta(days=365 * years)
    ix = _index(store).filter(pl.col("symbol").is_in(universe_syms))
    j = _idx_at(ix, as_of, "a").join(_idx_at(ix, end, "b"), on="symbol").with_columns(
        (pl.col("b") / pl.col("a") - 1).alias("r"))
    if j.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "y_ret": pl.Float64})
    lo, hi = j["r"].quantile(0.01), j["r"].quantile(0.99)
    j = j.with_columns(pl.col("r").clip(lo, hi))
    return j.select("symbol", (pl.col("r") - pl.col("r").mean()).alias("y_ret"))


#: Rows a date needs before its tails are clipped at the 1st and 99th percentiles.
MIN_CLIP_ROWS = 50


def forward_excess(store: Store, as_of: date, months: int, universe_syms: list[str]) -> pl.DataFrame:
    """The Momentum target: the split-free log return over the next `months`,
    less the median universe company's, tails clipped. Empty until the
    window has a close at its end (within 45 days)."""
    name = f"y_ret{months}"
    end = as_of + timedelta(days=round(months * 30.44))
    ix = _index(store).filter(pl.col("symbol").is_in(universe_syms))
    j = _idx_at(ix, as_of, "a").join(_idx_at(ix, end, "b"), on="symbol").filter(
        pl.col("b_mo") > pl.col("a_mo")).with_columns((pl.col("b") / pl.col("a")).log().alias("r"))
    if j.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, name: pl.Float64})
    if j.height >= MIN_CLIP_ROWS:
        j = j.with_columns(pl.col("r").clip(j["r"].quantile(0.01), j["r"].quantile(0.99)))
    return j.select("symbol", (pl.col("r") - pl.col("r").median()).alias(name))
