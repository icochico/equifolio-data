"""Point-in-time inputs for the Overview ratings.

`features_at(store, as_of, ratio_lag_days)` is what the ratings could have
known on `as_of`:
- statement figures (`financials_std`) from their `first_filed` date;
- the metric engine's ratios (`metric_values`) from `ratio_lag_days` after
  their period end (75 in the fit, 0 live, where everything stored is
  already filed);
- prices from the weekly close on or before the date.

The live job and the offline fit call this same function.

Market cap is carried from the latest quarter-end mark in `metric_values`
(13F-derived, on the filed share count) by the adjusted price move since, so a
split between the two cannot distort it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date, timedelta

import polars as pl

#: Flows, summed to TTM.
FLOW_FIELDS = ["revenue", "gross_profit", "cost_of_revenue", "net_income", "operating_cash_flow",
               "capex", "operating_income", "pretax_income", "interest_expense", "income_tax_expense",
               "depreciation_amortization"]
#: Balances, the latest filed.
BALANCE_FIELDS = ["total_assets", "total_liabilities", "stockholders_equity", "cash_and_equivalents",
                  "short_term_investments", "debt_total", "debt_current", "debt_noncurrent"]
FS_FIELDS = FLOW_FIELDS + BALANCE_FIELDS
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
        "SELECT symbol, if(metric = 'market_cap', 'mark', 'mv') AS source, period_type, dt, metric, "
        "argMax(value, ingested_at) AS val, dt AS known FROM metric_values "
        "WHERE dt >= {s:Date} AND metric IN {m:Array(String)} AND isFinite(value) "
        "GROUP BY symbol, period_type, dt, metric",
        {"s": since, "m": list(RATIO_METRICS) + ["market_cap"] + BASELINE_METRICS})
    px = _frame(ch,
        "SELECT symbol, toMonday(dt) AS wk, argMax(adj_close, dt) AS adj, argMax(close, dt) AS close "
        "FROM eod_bars FINAL WHERE dt >= {s:Date} AND adj_close > 0 GROUP BY symbol, wk",
        {"s": since - timedelta(days=400)})
    sic = dict(ch.query("SELECT symbol, any(sic) FROM company_profiles FINAL GROUP BY symbol").result_rows)
    g = _frame(ch,
        "SELECT symbol, filed, metric, scope, period_end, unit, low, high FROM company_guidance FINAL "
        "WHERE metric IN ('revenue', 'revenue_growth') AND basis = '' AND scope = 'year'")
    # `val`, not `value`: an aggregate aliased as its own column shadows it in WHERE.
    facts = pl.concat([fs, mv], how="vertical_relaxed").rename({"val": "value"}).with_columns(
        *(pl.col(c).cast(pl.Utf8) for c in ("symbol", "source", "period_type", "metric")),
        pl.col("dt").cast(pl.Date), pl.col("known").cast(pl.Date), pl.col("value").cast(pl.Float64))
    return Store(facts=facts, prices=px.with_columns(pl.col("symbol").cast(pl.Utf8), pl.col("wk").cast(pl.Date)),
                 sic={k: v or "" for k, v in sic.items()}, guidance=g.cast(GUIDANCE_SCHEMA, strict=False))


def _visible(store: Store, as_of: date, lag: int) -> pl.DataFrame:
    f = store.facts
    return f.filter(
        ((pl.col("source") == "fs") & (pl.col("known") <= as_of))
        | ((pl.col("source") == "mv") & (pl.col("dt") <= as_of - timedelta(days=lag)))
        | ((pl.col("source") == "mark") & (pl.col("dt") <= as_of))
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
         .select("symbol", name, f"{name}_end"))
    a = (v.filter((pl.col("metric") == metric) & (pl.col("period_type") == "annual")
                  & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=460)))
         .sort("dt").group_by("symbol").agg(pl.col("value").last().alias(name),
                                             pl.col("dt").last().alias(f"{name}_end")))
    return pl.concat([q, a.join(q.select("symbol"), on="symbol", how="anti")])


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


def _ebit() -> pl.Expr:
    return pl.coalesce(pl.col("pretax_income_t") + pl.col("interest_expense_t"), pl.col("operating_income_t"))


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
            pl.when(pl.col("interest_expense_t") > 0).then(_ebit() / pl.col("interest_expense_t"))
            .alias("interest_coverage")]


def roic_expr() -> pl.Expr:
    """ROIC from the filed statements, as a fraction: NOPAT TTM over the latest
    invested capital (debt + equity - cash).

    Not findata's `roic` metric: its EBIT is pretax income plus interest expense
    with every input required, so a filer that stops tagging interest has no
    ROIC at all — about 70% of stored values are NaN. Here EBIT falls back to
    operating income. Expects the `*_t` TTM and balance columns of features_at.
    """
    ebit = _ebit()
    rate = (pl.when(pl.col("pretax_income_t") > 0)
            .then(pl.col("income_tax_expense_t") / pl.col("pretax_income_t"))
            .clip(*TAX_CLAMP).fill_null(STATUTORY_TAX))
    ic = _debt() + pl.col("stockholders_equity") - pl.col("cash_and_equivalents").fill_null(0)
    return pl.when(ic > 0).then(ebit * (1 - rate) / ic)


def features_at(store: Store, as_of: date, ratio_lag_days: int) -> pl.DataFrame:
    v = _visible(store, as_of, ratio_lag_days)
    # Every company the store holds gets a row, even before any of its figures are visible.
    syms = pl.DataFrame({"symbol": sorted((set(store.facts["symbol"]) | set(store.prices["symbol"])) - {"SPY"})},
                        schema={"symbol": pl.Utf8})
    year_ago = as_of - timedelta(days=365)
    ttm = {m: _ttm(v, m, as_of, f"{m}_t") for m in FLOW_FIELDS}
    rev_prior = _ttm(v, "revenue", year_ago, "rev_p")  # the year before, as known on as_of
    bal = _latest(v.filter(pl.col("source") == "fs"), BALANCE_FIELDS, as_of)
    ratios = _latest(v.filter(pl.col("source") == "mv"), list(RATIO_METRICS) + BASELINE_METRICS, as_of)
    mark = (v.filter(pl.col("source") == "mark").sort("dt").group_by("symbol")
            .agg(pl.col("value").last().alias("mark_cap"), pl.col("dt").last().alias("mark_dt")))
    px_now = _px_at(store.prices, as_of)
    px_mark = (mark.join(store.prices, on="symbol").filter(
        (pl.col("wk") <= pl.col("mark_dt")) & (pl.col("wk") > pl.col("mark_dt") - pl.duration(days=10)))
        .sort("wk").group_by("symbol").agg(pl.col("adj").last().alias("adj_mark")))
    f = syms
    for t in ttm.values():
        f = f.join(t, on="symbol", how="left")
    f = (f.join(rev_prior, on="symbol", how="left").join(bal, on="symbol", how="left")
         .join(ratios, on="symbol", how="left").join(mark, on="symbol", how="left")
         .join(px_mark, on="symbol", how="left").join(px_now, on="symbol", how="left")
         .join(_quarter_growth(v, as_of), on="symbol", how="left")
         .join(_price_features(store.prices, as_of), on="symbol", how="left")
         .join(_guided(store, v, as_of), on="symbol", how="left"))
    gp = pl.coalesce(pl.col("gross_profit_t"), pl.col("revenue_t") - pl.col("cost_of_revenue_t"))
    mcap = pl.when(pl.col("adj_mark") > 0).then(pl.col("mark_cap") * pl.col("adj") / pl.col("adj_mark"))
    f = f.with_columns(mcap.alias("mcap"), pl.col("close").alias("price"), gp.alias("gp_t"),
                       roic_expr().alias("roic"))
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
        (pl.col("share_count_growth") / 100).alias("dilution"),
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
        pl.when(pl.col("operating_cash_flow_t") < 0)
        .then((pl.col("cash_and_equivalents").fill_null(0) + pl.col("short_term_investments").fill_null(0))
              / (-pl.col("operating_cash_flow_t") / 12))
        .when(pl.col("operating_cash_flow_t").is_not_null()).then(pl.lit(RUNWAY_CAP))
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
