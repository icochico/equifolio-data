"""Point-in-time inputs for the Overview ratings.

`features_at(store, as_of, ratio_lag_days)` is what the ratings could have
known on `as_of`:
- statement figures (`financials_std`) from their `first_filed` date;
- the metric engine's ratios (`metric_values`) from `ratio_lag_days` after
  their period end (75 in the fit, 0 live, where everything stored is
  already filed);
- prices from the weekly close on or before the date.

The live job and the offline fit call this same function.

Market cap is the filed share count times the close. The vendor's closes are
split-adjusted to today's basis while a share count is on the basis of its own
period end, so the count is put on today's basis with the split factor F at its
period end (unadjusted / adjusted close: every split since). F comes from the
SEC fails-to-deliver file, which prints the unadjusted close, then from
corporate_actions, then 1. The price on a past date, for the $1 floor and the
log price, is the close times F on that date. (findata's quarter-end market cap
marks begin in 2024, too late for the fit.)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import date, timedelta

import polars as pl

#: Flows, summed to TTM.
FLOW_FIELDS = ["revenue", "gross_profit", "cost_of_revenue", "net_income", "operating_cash_flow",
               "capex", "operating_income", "pretax_income", "interest_expense", "income_tax_expense",
               "depreciation_amortization", "buybacks"]
#: Balances, the latest filed.
SHARE_FIELDS = ["shares_outstanding", "shares_diluted"]
BALANCE_FIELDS = ["total_assets", "total_liabilities", "current_liabilities", "stockholders_equity", "cash_and_equivalents",
                  "short_term_investments", "debt_total", "debt_current", "debt_noncurrent"]
FS_FIELDS = FLOW_FIELDS + BALANCE_FIELDS + SHARE_FIELDS
#: metric_values ratio -> divisor that turns it into the YAML's unit
RATIO_METRICS = {"revenue_cagr_3y": 100, "growth_consistency_score": 1, "gross_margin": 100,
                 "margin_stability": 1, "cash_conversion": 1, "accrual_ratio": 100,
                 "piotroski_f_score": 1, "share_count_growth": 100,
                 "total_shareholder_return_payout": 100, "eps_stability": 1}
#: Scores the new ratings must beat (the fit's baselines); not inputs.
BASELINE_METRICS = ["growth_score", "profitability_score", "financial_health_score", "altman_z_score"]
RATIO_LAG_DAYS = 75
STALE_DAYS = 460
GUIDANCE_SCHEMA = {"symbol": pl.Utf8, "filed": pl.Date, "metric": pl.Utf8, "scope": pl.Utf8,
                   "period_end": pl.Date, "unit": pl.Utf8, "low": pl.Float64, "high": pl.Float64}
#: Fails-to-deliver price / vendor close, median per symbol and week (Monday; raw, snapped on use).
SPLITS_SCHEMA = {"symbol": pl.Utf8, "wk": pl.Date, "f": pl.Float64}
#: corporate_actions splits: new shares per old share, on the ex-date.
ACTIONS_SCHEMA = {"symbol": pl.Utf8, "dt": pl.Date, "ratio": pl.Float64}
LENDER_SIC = [(6000, 6499), (6700, 6799)]
ROIC_HURDLE = 0.08
#: The tax rate NOPAT is struck at is clamped to this range; a loss year or an
#: unfiled tax line takes the statutory rate.
TAX_CLAMP = (0.0, 0.35)
STATUTORY_TAX = 0.21
RUNWAY_CAP = 120.0


@dataclass
class Store:
    facts: pl.DataFrame
    prices: pl.DataFrame
    sic: dict[str, str]
    guidance: pl.DataFrame
    splits: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=SPLITS_SCHEMA))
    actions: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=ACTIONS_SCHEMA))
    #: ordinary shares per US depositary share, for foreign filers listed as ADRs
    adr: dict[str, float] = field(default_factory=dict)


def _frame(ch, sql: str, params: dict | None = None) -> pl.DataFrame:  # pragma: no cover - db
    return pl.from_arrow(ch.query_arrow(sql, parameters=params or {}))


def load_store(ch, since: date) -> Store:  # pragma: no cover - db
    fs = _frame(ch,
        "SELECT symbol, 'fs' AS source, period_type, period_end AS dt, field AS metric, "
        "argMax(value, filed) AS val, min(first_filed) AS known FROM financials_std FINAL "
        "WHERE period_end >= {s:Date} AND field IN {f:Array(String)} "
        "GROUP BY symbol, period_type, period_end, field",
        {"s": since, "f": FS_FIELDS})
    mv = _frame(ch,
        "SELECT symbol, 'mv' AS source, period_type, dt, metric, "
        "argMax(value, ingested_at) AS val, dt AS known FROM metric_values "
        "WHERE dt >= {s:Date} AND metric IN {m:Array(String)} AND isFinite(value) "
        "GROUP BY symbol, period_type, dt, metric",
        {"s": since, "m": list(RATIO_METRICS) + BASELINE_METRICS})
    px = _frame(ch,
        "SELECT symbol, toMonday(dt) AS wk, argMax(adj_close, dt) AS adj, argMax(close, dt) AS close "
        "FROM eod_bars FINAL WHERE dt >= {s:Date} AND adj_close > 0 GROUP BY symbol, wk",
        {"s": since - timedelta(days=400)})
    sic = dict(ch.query("SELECT symbol, any(sic) FROM company_profiles FINAL GROUP BY symbol").result_rows)
    g = _frame(ch,
        "SELECT symbol, filed, metric, scope, period_end, unit, low, high FROM company_guidance FINAL "
        "WHERE metric IN ('revenue', 'revenue_growth') AND basis = '' AND scope = 'year'")
    # `val`, not `value`: an aggregate aliased as its own column shadows it in WHERE.
    splits = _frame(ch,
        "SELECT f.symbol AS symbol, toMonday(f.settlement_date) AS wk, median(f.px / b.close) AS f "
        "FROM (SELECT symbol, settlement_date, any(price) AS px FROM fails_to_deliver "
        "      WHERE settlement_date >= {s:Date} AND price > 0 GROUP BY symbol, settlement_date) AS f "
        "ASOF JOIN (SELECT symbol, dt, close FROM eod_bars WHERE dt >= {s0:Date} AND close > 0) AS b "
        "ON f.symbol = b.symbol AND f.settlement_date > b.dt "
        "WHERE dateDiff('day', b.dt, f.settlement_date) <= 5 "
        "GROUP BY symbol, wk",
        {"s": since, "s0": since - timedelta(days=10)})
    actions = _frame(ch,
        "SELECT symbol, dt, any(amount) AS ratio FROM corporate_actions FINAL "
        "WHERE kind = 'split' AND amount > 0 GROUP BY symbol, dt")
    adr = dict(ch.query("SELECT symbol, argMax(ratio, filed) FROM adr_ratios FINAL WHERE ratio > 0 "
                        "GROUP BY symbol").result_rows)
    facts = pl.concat([fs, mv], how="vertical_relaxed").rename({"val": "value"}).with_columns(
        *(pl.col(c).cast(pl.Utf8) for c in ("symbol", "source", "period_type", "metric")),
        pl.col("dt").cast(pl.Date), pl.col("known").cast(pl.Date), pl.col("value").cast(pl.Float64))
    prices, splits = repair_prices(px.with_columns(pl.col("symbol").cast(pl.Utf8), pl.col("wk").cast(pl.Date)),
                                   splits.cast(SPLITS_SCHEMA, strict=False))
    return Store(facts=facts, prices=prices,
                 sic={k: v or "" for k, v in sic.items()}, guidance=g.cast(GUIDANCE_SCHEMA, strict=False),
                 splits=splits, actions=actions.cast(ACTIONS_SCHEMA, strict=False),
                 adr={k: float(v) for k, v in adr.items()})


def _visible(store: Store, as_of: date, lag: int) -> pl.DataFrame:
    f = store.facts
    return f.filter(
        ((pl.col("source") == "fs") & (pl.col("known") <= as_of))
        | ((pl.col("source") == "mv") & (pl.col("dt") <= as_of - timedelta(days=lag)))
    ).filter(pl.col("dt") > as_of - timedelta(days=STALE_DAYS + 400))


def _ttm(v: pl.DataFrame, metric: str, cutoff: date, name: str) -> pl.DataFrame:
    """Four consecutive quarters ending within 200 days of `cutoff`, else the
    latest fiscal year within 460 days."""
    q = (v.filter((pl.col("metric") == metric) & (pl.col("period_type") == "quarterly")
                  & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=400)))
         .sort("dt", descending=True).group_by("symbol", maintain_order=True).head(4)
         .group_by("symbol").agg(pl.col("value").sum().alias(name), pl.col("dt").max().alias(f"{name}_end"),
                                 pl.col("dt").min().alias("_first"), pl.len().alias("_n"))
         .filter((pl.col("_n") == 4) & ((pl.col(f"{name}_end") - pl.col("_first")).dt.total_days() <= 300)
                 & ((pl.lit(cutoff) - pl.col(f"{name}_end")).dt.total_days() <= 200))
         .select("symbol", name, f"{name}_end", pl.lit("q").alias(f"{name}_kind")))
    a = (v.filter((pl.col("metric") == metric) & (pl.col("period_type") == "annual")
                  & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=460)))
         .sort("dt").group_by("symbol").agg(pl.col("value").last().alias(name),
                                             pl.col("dt").last().alias(f"{name}_end"))
         .with_columns(pl.lit("a").alias(f"{name}_kind")))
    return pl.concat([q, a.join(q.select("symbol"), on="symbol", how="anti")])


def _ttm_year_before(v: pl.DataFrame, metric: str, cur: pl.DataFrame, name: str) -> pl.DataFrame:
    """The TTM ending a year (+/-24 days) before each symbol's current TTM, of
    the same kind (four quarters, or one fiscal year). `cur` carries `end` and
    `kind`. Cutting at the date a year back instead compared nine months of
    growth between a quarter end and its 10-Q, and a fiscal year with itself
    before an annual filer's 10-K."""
    m = v.filter(pl.col("metric") == metric)
    q = (cur.filter(pl.col("kind") == "q").join(m.filter(pl.col("period_type") == "quarterly"), on="symbol")
         .filter((pl.col("dt") <= pl.col("end") - pl.duration(days=341))
                 & (pl.col("dt") > pl.col("end") - pl.duration(days=365 + 400)))
         .sort("dt", descending=True).group_by("symbol", maintain_order=True).head(4)
         .group_by("symbol").agg(pl.col("value").sum().alias(name), pl.col("dt").max().alias("_last"),
                                 pl.col("dt").min().alias("_first"), pl.len().alias("_n"), pl.col("end").first())
         .filter((pl.col("_n") == 4) & ((pl.col("_last") - pl.col("_first")).dt.total_days() <= 300)
                 & ((pl.col("end") - pl.col("_last")).dt.total_days() <= 389))
         .select("symbol", name))
    a = (cur.filter(pl.col("kind") == "a").join(m.filter(pl.col("period_type") == "annual"), on="symbol")
         .filter(((pl.col("end") - pl.col("dt")).dt.total_days() - 365).abs() <= 24)
         .sort("dt").group_by("symbol").agg(pl.col("value").last().alias(name)))
    return pl.concat([q, a])


def _latest(v: pl.DataFrame, metrics: list[str], cutoff: date) -> pl.DataFrame:
    """Latest value of each metric by period end, within STALE_DAYS; wide."""
    l = (v.filter(pl.col("metric").is_in(metrics) & (pl.col("dt") <= cutoff)
                  & (pl.col("dt") > cutoff - timedelta(days=STALE_DAYS)))
         .sort("dt").group_by("symbol", "metric").agg(pl.col("value").last(), pl.col("dt").last()))
    if l.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, **{m: pl.Float64 for m in metrics}})
    wide = l.pivot(on="metric", index="symbol", values="value")
    for m in metrics:
        if m not in wide.columns:
            wide = wide.with_columns(pl.lit(None, dtype=pl.Float64).alias(m))
    return wide


def _px_at(prices: pl.DataFrame, d: date) -> pl.DataFrame:
    return (prices.filter((pl.col("wk") <= d) & (pl.col("wk") > d - timedelta(days=10)))
            .sort("wk").group_by("symbol").agg(pl.col("adj").last(), pl.col("close").last()))


def _quarter_growth(v: pl.DataFrame, cutoff: date) -> pl.DataFrame:
    q = v.filter((pl.col("metric") == "revenue") & (pl.col("period_type") == "quarterly")
                 & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=200)))
    last = q.sort("dt").group_by("symbol").agg(pl.col("dt").last().alias("q0"), pl.col("value").last().alias("r0"))
    prev = v.filter((pl.col("metric") == "revenue") & (pl.col("period_type") == "quarterly")).select(
        "symbol", pl.col("dt").alias("qa"), pl.col("value").alias("ra"))
    j = last.join(prev, on="symbol").filter(
        ((pl.col("q0") - pl.col("qa")).dt.total_days() - 365).abs() <= 24)
    return (j.sort("qa").group_by("symbol").agg(pl.col("r0").last(), pl.col("ra").last(), pl.col("q0").last())
            .with_columns(pl.when(pl.col("ra") > 0).then(pl.col("r0") / pl.col("ra") - 1).alias("rev_growth_q"))
            .select("symbol", "rev_growth_q"))


def _price_features(prices: pl.DataFrame, d: date) -> pl.DataFrame:
    """52-week log excess return over SPY and annualised weekly volatility."""
    w = prices.filter((pl.col("wk") <= d) & (pl.col("wk") > d - timedelta(weeks=53))).sort("symbol", "wk")
    r = w.with_columns((pl.col("adj") / pl.col("adj").shift(1).over("symbol")).log().alias("lr"))
    agg = r.group_by("symbol").agg(pl.col("lr").drop_nulls().sum().alias("cum"),
                                    pl.col("lr").drop_nulls().std().alias("sd"),
                                    pl.col("lr").drop_nulls().len().alias("n"))
    spy = agg.filter(pl.col("symbol") == "SPY")["cum"]
    m = float(spy[0]) if len(spy) else 0.0
    return agg.filter(pl.col("n") >= 40).select(
        "symbol", (pl.col("cum") - m).alias("exret_1y"), (pl.col("sd") * math.sqrt(52)).alias("sigma_1y"))


def _guided(store: Store, v: pl.DataFrame, cutoff: date) -> pl.DataFrame:
    g = store.guidance.filter((pl.col("filed") <= cutoff) & (pl.col("period_end") >= cutoff - timedelta(days=45)))
    if g.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "guided_growth": pl.Float64})
    g = g.sort("period_end", "filed").group_by("symbol").agg(pl.all().first())  # soonest open year, newest filing
    g = g.sort("filed").group_by("symbol").agg(pl.all().last())
    base = v.filter((pl.col("metric") == "revenue") & (pl.col("period_type") == "annual")).select(
        "symbol", pl.col("dt").alias("bdt"), pl.col("value").alias("base"))
    j = g.join(base, on="symbol", how="left").filter(
        pl.col("bdt").is_null() | (((pl.col("period_end") - pl.col("bdt")).dt.total_days() - 365).abs() <= 24))
    mid = (pl.col("low") + pl.col("high")) / 2
    return j.group_by("symbol").agg(pl.all().last()).select(
        "symbol",
        pl.when(pl.col("metric") == "revenue_growth").then(mid / 100)
        .when((pl.col("metric") == "revenue") & (pl.col("base") > 0)).then(mid / pl.col("base") - 1)
        .alias("guided_growth"))


def _snap(r: pl.Expr, tol: float = 0.04) -> pl.Expr:
    """A raw split factor to the split ratio it must be (k or 1/k, or 3:2 and
    2:3), or null when it is none: a reused ticker or a stale print. A weekly
    price move carries the week's return too, so it is snapped with a wider `tol`."""
    up, dn = r.round(), (1 / r).round()
    return (pl.when((r - 1).abs() < min(tol, 0.03)).then(1.0)
            .when((up >= 2) & ((r / up - 1).abs() < tol)).then(up)
            .when((dn >= 2) & ((r * dn - 1).abs() < tol)).then(1 / dn)
            .when((r - 1.5).abs() < min(tol, 0.06)).then(1.5)
            .when((r - 2 / 3).abs() < min(tol, 0.04)).then(2 / 3))


def repair_prices(prices: pl.DataFrame, splits: pl.DataFrame) -> tuple[pl.DataFrame, pl.DataFrame]:
    """Undo a split the vendor series left half-adjusted.

    eod_bars is re-written over a recent window only, so after a split the rows
    before the window stay on the old basis and the series jumps by the split
    ratio in a week nothing happened (APH, September 2026: 172 -> 78). A weekly
    move of a split ratio k is an artifact when fails-to-deliver says the
    unadjusted price did not make it: the factor F (unadjusted / vendor close)
    moves by 1/k across the same week. A real collapse moves both. The weeks
    before an artifact are rescaled onto the later basis, and F with them.
    """
    if prices.is_empty() or splits.is_empty():
        return prices, splits
    sp = splits.select("symbol", "wk", _snap(pl.col("f")).alias("fs")).drop_nulls()
    p = prices.sort("symbol", "wk").with_columns(
        (pl.col("adj") / pl.col("adj").shift(1).over("symbol")).alias("_r"),
        pl.col("wk").shift(1).over("symbol").alias("_wb"), pl.col("wk").shift(-1).over("symbol").alias("_wa"))
    # The week a re-write starts mixes both bases: compare the weeks either side.
    p = (p.with_columns(_snap(pl.col("_r"), tol=0.15).alias("_k"))
         .join(sp.rename({"wk": "_wb", "fs": "_fb"}), on=["symbol", "_wb"], how="left")
         .join(sp.rename({"wk": "_wa", "fs": "_fa"}), on=["symbol", "_wa"], how="left"))
    art = ((pl.col("_k") != 1) & ((pl.col("_k") * pl.col("_fa") / pl.col("_fb") - 1).abs() < 0.1)).fill_null(False)
    p = p.with_columns(pl.when(art).then(pl.col("_k")).otherwise(1.0).log().alias("_lg")).sort("symbol", "wk")
    # corr(w): the product of the artifacts strictly after w.
    p = p.with_columns((pl.col("_lg").reverse().cum_sum().reverse().over("symbol") - pl.col("_lg")).exp()
                       .alias("_corr"))
    fixed = p.with_columns(pl.col("adj") * pl.col("_corr"), pl.col("close") * pl.col("_corr"))
    sp_out = (splits.join(fixed.select("symbol", "wk", "_corr"), on=["symbol", "wk"], how="left")
              .select("symbol", "wk", (pl.col("f") / pl.col("_corr").fill_null(1.0)).alias("f")))
    return fixed.select(prices.columns), sp_out


def split_factor(store: Store, keys: pl.DataFrame) -> pl.DataFrame:
    """F at each (symbol, t) in `keys`: unadjusted / adjusted close, the product
    of every split after t. Fails-to-deliver for t's week (or the latest in
    the six weeks before), else corporate_actions, else 1."""
    k = keys.select("symbol", "t").unique().with_columns(pl.col("t").dt.truncate("1w").alias("wk")).sort("wk")
    ftd = (k.join_asof(store.splits.sort("wk"), on="wk", by="symbol", strategy="backward", check_sortedness=False,
                       tolerance=timedelta(days=42))
           .select("symbol", "t", _snap(pl.col("f")).alias("f_ftd")))
    ca = (k.join(store.actions, on="symbol").filter(pl.col("dt") > pl.col("t"))
          .group_by("symbol", "t").agg(pl.col("ratio").log().sum().exp().alias("f_ca")))
    return (k.select("symbol", "t").join(ftd, on=["symbol", "t"], how="left")
            .join(ca, on=["symbol", "t"], how="left")
            .select("symbol", "t", pl.coalesce("f_ftd", "f_ca", pl.lit(1.0)).alias("f")))


def _shares_at(v: pl.DataFrame, cutoff: date) -> pl.DataFrame:
    """The latest filed share count and its period end. The point count
    (outstanding) is preferred. When the weighted diluted count of about the
    same period differs from it by more than 2x, the larger stands: a small
    outstanding count is a mis-tag (IREN filed 2 shares for June 2026), and a
    small diluted count is an Up-C's Class A alone (Blue Owl, Kinetik)."""
    s = v.filter((pl.col("source") == "fs") & pl.col("metric").is_in(SHARE_FIELDS) & (pl.col("value") > 0)
                 & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=STALE_DAYS)))
    last = lambda m: (s.filter(pl.col("metric") == m).sort("dt").group_by("symbol")  # noqa: E731
                      .agg(pl.col("value").last().alias(m), pl.col("dt").last().alias(f"{m}_dt")))
    j = last("shares_outstanding").join(last("shares_diluted"), on="symbol", how="full", coalesce=True)
    sane = (pl.col("shares_diluted").is_null()
            | (pl.col("shares_diluted_dt") < pl.col("shares_outstanding_dt") - pl.duration(days=120))
            | ((pl.col("shares_outstanding") / pl.col("shares_diluted")).is_between(0.5, 2.0)))
    use_out = pl.col("shares_outstanding").is_not_null() & (
        sane | (pl.col("shares_outstanding") > pl.col("shares_diluted")))
    return j.select("symbol",
                    pl.when(use_out).then(pl.col("shares_outstanding")).otherwise(pl.col("shares_diluted")).alias("shares"),
                    pl.when(use_out).then(pl.col("shares_outstanding_dt")).otherwise(pl.col("shares_diluted_dt")).alias("t"))


def _interest() -> pl.Expr:
    """TTM interest, only when it covers the same period as pretax income: a
    filer whose quarterly interest tags stop falls back to its fiscal year,
    which must not be added to four other quarters (FLNC read -80x coverage)."""
    return pl.when(pl.col("interest_expense_t_end") == pl.col("pretax_income_t_end")).then(pl.col("interest_expense_t"))


#: A share count falling faster than this must be paid for in buybacks to be believed.
SHRINK_CHECK = 0.08


def _dilution() -> pl.Expr:
    """Share count growth over a year, as a fraction. A fall of more than 8%
    stands only if TTM buybacks paid for at least half of it at today's market
    value. findata reads an Up-C's diluted count dropping its Class B units as
    a buyback (FLNC: -25%, no cash spent) and many unadjusted reverse splits as
    -99.9%; 310 of its readings this year are below -10%."""
    g = pl.col("share_count_growth") / 100
    paid = pl.col("buybacks_t").abs().fill_null(0) >= 0.5 * (-g) * pl.col("mcap")
    return pl.when(g >= -SHRINK_CHECK).then(g).when(paid).then(g)


def _ebit() -> pl.Expr:
    # Operating income, so a one-off gain below it stays out (TDC's March 2026
    # disposal: pretax 437 on operating -36); else pretax + same-period interest;
    # else pretax alone (FLNC files no operating income).
    return pl.coalesce(pl.col("operating_income_t"), pl.col("pretax_income_t") + _interest(),
                       pl.col("pretax_income_t"))


def _debt() -> pl.Expr:
    return pl.coalesce(pl.col("debt_total"),
                       pl.col("debt_current").fill_null(0) + pl.col("debt_noncurrent").fill_null(0))


def leverage_exprs() -> list[pl.Expr]:
    """Net debt over TTM EBITDA (null when EBITDA is not positive: the ratio
    inverts) and TTM EBIT over TTM interest. findata's debt_to_ebitda divides
    by a single quarter's EBITDA, so these are built here too."""
    ebitda = pl.col("operating_income_t") + pl.col("depreciation_amortization_t").fill_null(0)
    net_debt = (_debt() - pl.col("cash_and_equivalents").fill_null(0)
                - pl.col("short_term_investments").fill_null(0))
    return [pl.when(ebitda > 0).then(net_debt / ebitda).alias("net_debt_ebitda"),
            pl.when(_interest() > 0).then(_ebit() / _interest()).alias("interest_coverage")]


def roic_expr() -> pl.Expr:
    """ROIC from the filed statements, as a fraction: NOPAT TTM over the latest
    invested capital, measured from the operating side (total assets - cash -
    the current liabilities that are not debt), else debt + equity - cash.
    The operating side needs no debt tags: 41 of 250 recent convertible issuers
    (FLNC, DDOG, MDB, SHOP) file their notes under tags the normaliser does not
    map, which shrank FLNC's capital from ~$760M to $71M (ROIC -45%).

    Not findata's `roic` metric: its EBIT is pretax income plus interest expense
    with every input required, so a filer that stops tagging interest has no
    ROIC at all — about 70% of stored values are NaN. Here EBIT falls back to
    operating income. Expects the `*_t` TTM and balance columns of features_at.
    """
    ebit = _ebit()
    rate = (pl.when(pl.col("pretax_income_t") > 0)
            .then(pl.col("income_tax_expense_t") / pl.col("pretax_income_t"))
            .clip(*TAX_CLAMP).fill_null(STATUTORY_TAX))
    cash = pl.col("cash_and_equivalents").fill_null(0) + pl.col("short_term_investments").fill_null(0)
    operating = (pl.col("total_assets") - cash
                 - (pl.col("current_liabilities") - pl.col("debt_current").fill_null(0)))
    financing = _debt() + pl.col("stockholders_equity") - pl.col("cash_and_equivalents").fill_null(0)
    ic = pl.coalesce(operating, financing)
    return pl.when(ic > 0).then(ebit * (1 - rate) / ic)


def features_at(store: Store, as_of: date, ratio_lag_days: int) -> pl.DataFrame:
    v = _visible(store, as_of, ratio_lag_days)
    # Every company the store holds gets a row, even before any of its figures are visible.
    syms = pl.DataFrame({"symbol": sorted((set(store.facts["symbol"]) | set(store.prices["symbol"])) - {"SPY"})},
                        schema={"symbol": pl.Utf8})
    ttm = {m: _ttm(v, m, as_of, f"{m}_t") for m in FLOW_FIELDS}
    rev_prior = _ttm_year_before(v, "revenue", ttm["revenue"].select(
        "symbol", pl.col("revenue_t_end").alias("end"), pl.col("revenue_t_kind").alias("kind")), "rev_p")
    bal = _latest(v.filter(pl.col("source") == "fs"), BALANCE_FIELDS, as_of)
    ratios = _latest(v.filter(pl.col("source") == "mv"), list(RATIO_METRICS) + BASELINE_METRICS, as_of)
    px_now = _px_at(store.prices, as_of)
    sh = _shares_at(v, as_of)
    f_then = split_factor(store, sh).rename({"f": "f_shares"})
    f_now = split_factor(store, syms.with_columns(pl.lit(as_of).alias("t"))).select("symbol", pl.col("f").alias("f_now"))
    size = (sh.join(f_then, on=["symbol", "t"], how="left").join(px_now, on="symbol")
            .with_columns(pl.col("symbol").replace_strict(store.adr, default=1.0, return_dtype=pl.Float64).alias("_adr"))
            .select("symbol", (pl.col("close") * pl.col("shares") * pl.col("f_shares") / pl.col("_adr")).alias("mcap")))
    f = syms
    for t in ttm.values():
        f = f.join(t, on="symbol", how="left")
    f = (f.join(rev_prior, on="symbol", how="left").join(bal, on="symbol", how="left")
         .join(ratios, on="symbol", how="left").join(size, on="symbol", how="left")
         .join(px_now, on="symbol", how="left").join(f_now, on="symbol", how="left")
         .join(_quarter_growth(v, as_of), on="symbol", how="left")
         .join(_price_features(store.prices, as_of), on="symbol", how="left")
         .join(_guided(store, v, as_of), on="symbol", how="left"))
    gp = pl.coalesce(pl.col("gross_profit_t"), pl.col("revenue_t") - pl.col("cost_of_revenue_t"))
    f = f.with_columns((pl.col("close") * pl.col("f_now")).alias("price"), gp.alias("gp_t"),
                       roic_expr().alias("roic"), _ebit().alias("ebit"))
    mta = pl.col("mcap") + pl.col("total_liabilities")
    fcf = pl.col("operating_cash_flow_t") - pl.col("capex_t").abs()
    tot = f.filter(pl.col("mcap") > 0)["mcap"].sum() or 1.0
    sic_col = pl.col("symbol").replace_strict(store.sic, default="")
    sic_num = sic_col.str.slice(0, 4).cast(pl.Int32, strict=False)
    lender = pl.any_horizontal([(sic_num >= lo) & (sic_num <= hi) for lo, hi in LENDER_SIC]).fill_null(False)
    out = f.with_columns(
        sic_col.alias("sic"),
        (pl.col("mcap") >= 50e6).fill_null(False).alias("_big"),
        pl.col("revenue_t").alias("rev_ttm"),
        pl.when(pl.col("rev_p") > 0).then(pl.col("revenue_t") / pl.col("rev_p") - 1).alias("rev_growth_ttm"),
    ).with_columns(
        (pl.col("rev_growth_q") - pl.col("rev_growth_ttm")).alias("rev_accel"),
        (pl.col("revenue_cagr_3y") / 100).alias("rev_cagr_3y"),
        pl.col("growth_consistency_score").alias("growth_consistency"),
        _dilution().alias("dilution"),
        pl.when(pl.col("revenue_t") > 0).then(pl.col("revenue_t").log()).alias("log_revenue"),
        (pl.col("gross_margin") / 100).alias("gross_margin"),
        (pl.col("roic") - ROIC_HURDLE).alias("roic_spread"),
        pl.when(pl.col("total_assets") > 0).then(pl.col("gp_t") / pl.col("total_assets")).alias("gp_assets"),
        (pl.col("accrual_ratio") / 100).alias("accrual_ratio"),
        pl.col("piotroski_f_score").alias("piotroski"),
        (pl.col("total_shareholder_return_payout") / 100).alias("payout"),
        pl.when(mta > 0).then(pl.col("net_income_t") / mta).alias("nimta"),
        pl.when(mta > 0).then(pl.col("total_liabilities") / mta).alias("tlmta"),
        pl.when(mta > 0).then(pl.col("cash_and_equivalents") / mta).alias("cashmta"),
        pl.when(pl.col("mcap") > 0).then((pl.col("mcap") / tot).log()).alias("rsize"),
        pl.when(pl.col("price") > 0).then(pl.min_horizontal(pl.col("price"), pl.lit(15.0)).log()).alias("log_price"),
        pl.when(pl.col("mcap") > 0).then(pl.col("stockholders_equity") / pl.col("mcap")).alias("book_to_market"),
        *leverage_exprs(),
        pl.when((pl.col("operating_cash_flow_t") < 0)
                & (pl.col("cash_and_equivalents").is_not_null() | pl.col("short_term_investments").is_not_null()))
        .then((pl.col("cash_and_equivalents").fill_null(0) + pl.col("short_term_investments").fill_null(0))
              / (-pl.col("operating_cash_flow_t") / 12))
        .when(pl.col("operating_cash_flow_t") >= 0).then(pl.lit(RUNWAY_CAP))
        .alias("runway_months"),
        pl.when(pl.col("mcap") > 0).then(pl.col("revenue_t") / pl.col("mcap")).alias("ps_yield"),
        pl.when(pl.col("mcap") > 0).then(fcf / pl.col("mcap")).alias("fcf_yield"),
        pl.when(pl.col("mcap") > 0).then(pl.col("net_income_t") / pl.col("mcap")).alias("earnings_yield"),
        ((pl.col("mcap") >= 50e6) & (pl.col("price") >= 1.0)).fill_null(False).alias("in_universe"),
        ((pl.col("mcap") >= 500e6) & (pl.col("price") >= 2.0)).fill_null(False).alias("in_value_universe"),
        lender.alias("is_lender"),
        pl.max_horizontal("revenue_t_end", "net_income_t_end").cast(pl.Utf8).alias("period_end"),
    )
    return out.drop("_big")
