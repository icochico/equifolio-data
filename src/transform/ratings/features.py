"""Point-in-time inputs for the Overview ratings.

`features_at(store, as_of, ratio_lag_days)` is what the ratings could have
known on `as_of`:
- statement figures (`financials_std`) from their `first_filed` date;
- the metric engine's ratios (`metric_values`) from `ratio_lag_days` after
  their period end (75 in the fit, 0 live, where everything stored is
  already filed);
- prices from the resellable month-end close on or before the date
  (`prices.py`: IEX, else fails-to-deliver, else the 13F mark). No vendor
  price is read (spec §12).

The live job and the offline fit call this same function.

Market cap is the filed share count times that close. Both are as reported, so
the only correction is for a split between the share count's period end and the
price's month: confirmed splits from the monthly series, and corporate_actions.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import polars as pl

from src import share_classes
from src.ingest import sic_overrides
from src.transform.ratings import prices as P

#: Flows, summed to TTM.
FLOW_FIELDS = ["revenue", "gross_profit", "cost_of_revenue", "net_income", "operating_cash_flow",
               "capex", "operating_income", "pretax_income", "interest_expense", "income_tax_expense",
               "depreciation_amortization", "buybacks",
               # insurers (normalised from XBRL; see metrics/registry/facts.yaml)
               "premiums_written_gross", "premiums_earned_net", "premiums_written_net", "claims_incurred_net"]
#: Balances, the latest filed.
SHARE_FIELDS = ["shares_outstanding", "shares_diluted"]
BALANCE_FIELDS = ["total_assets", "total_liabilities", "current_liabilities", "stockholders_equity", "cash_and_equivalents",
                  "short_term_investments", "debt_total", "debt_current", "debt_noncurrent",
                  "investments", "claims_reserves", "unearned_premiums"]
FS_FIELDS = FLOW_FIELDS + BALANCE_FIELDS + SHARE_FIELDS
#: metric_values ratio -> divisor that turns it into the YAML's unit
RATIO_METRICS = {"revenue_cagr_3y": 100, "growth_consistency_score": 1,
                 "margin_stability": 1, "cash_conversion": 1, "accrual_ratio": 100,
                 "piotroski_f_score": 1, "share_count_growth": 100,
                 "total_shareholder_return_payout": 100, "eps_stability": 1,
                 # Forensic scores (Phase 3 candidates for Quality and Health).
                 "beneish_m_score": 1, "altman_z_double_prime": 1}
#: Scores the new ratings must beat (the fit's baselines); not inputs.
BASELINE_METRICS = ["growth_score", "profitability_score", "financial_health_score", "altman_z_score"]
RATIO_LAG_DAYS = 75
STALE_DAYS = 460
GUIDANCE_SCHEMA = {"symbol": pl.Utf8, "filed": pl.Date, "metric": pl.Utf8, "scope": pl.Utf8,
                   "period_end": pl.Date, "unit": pl.Utf8, "low": pl.Float64, "high": pl.Float64}
#: corporate_actions splits: new shares per old share, on the ex-date.
ACTIONS_SCHEMA = {"symbol": pl.Utf8, "dt": pl.Date, "ratio": pl.Float64}
LENDER_SIC = [(6000, 6499), (6700, 6799)]
ROIC_HURDLE = 0.08
#: Property-casualty, surety and title carriers: the ones a loss ratio describes.
PC_SIC = ["6331", "6351", "6361"]
#: The tax rate NOPAT is struck at is clamped to this range; a loss year or an
#: unfiled tax line takes the statutory rate.
TAX_CLAMP = (0.0, 0.35)
STATUTORY_TAX = 0.21
RUNWAY_CAP = 120.0


@dataclass
class Store:
    facts: pl.DataFrame
    sic: dict[str, str]
    guidance: pl.DataFrame
    #: resellable month-end closes (prices.MONTHLY_SCHEMA)
    monthly: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=P.MONTHLY_SCHEMA))
    actions: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=ACTIONS_SCHEMA))
    #: ordinary shares per US depositary share, for foreign filers listed as ADRs
    adr: dict[str, float] = field(default_factory=dict)
    #: IEX overnight split-sized moves, and the months IEX traded each symbol
    jumps: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=P.JUMPS_SCHEMA))
    iex_months: pl.DataFrame = field(default_factory=lambda: pl.DataFrame(schema=P.IEX_MONTHS_SCHEMA))
    _rets: pl.DataFrame | None = field(default=None, repr=False)
    _mkt: pl.DataFrame | None = field(default=None, repr=False)

    def returns(self) -> tuple[pl.DataFrame, pl.DataFrame]:
        """Split-free monthly returns and the median company's, computed once."""
        if self._rets is None:
            sh = (self.facts.filter((pl.col("source") == "fs") & pl.col("metric").is_in(SHARE_FIELDS))
                  .group_by("symbol", "dt").agg(pl.col("value").max().alias("shares")))
            self._rets = P.split_returns(self.monthly, sh, self.actions, self.jumps, self.iex_months)
            self._mkt = P.market_returns(self._rets)
        return self._rets, self._mkt


def _frame(ch, sql: str, params: dict | None = None) -> pl.DataFrame:  # pragma: no cover - db
    return pl.from_arrow(ch.query_arrow(sql, parameters=params or {}))


def fs_facts_sql() -> str:
    """Statement figures from their first filing, and a new listing's balance
    after its offering.

    A listing's statements stop at the quarter before its IPO, and its market
    value counts the shares it sold: Anthropic's Health rating priced
    book-to-market on -$149.9bn of equity (the convertible preferred sits
    outside it) and counted $131.8bn of cash and investments, against $141.1bn
    and $244.6bn once the offering closed. The prospectus's as-adjusted
    balance (prospectus_financials) is read as balance observations at the
    IPO, known from it, so `_latest` takes them over September's and a later
    10-Q or 10-K takes over by date. Only for listings whose prospectus is
    bridged into financials_std, the scope compute._ipo_balance_sql uses: a
    backfilled past IPO keeps its filed history."""
    return (
        "SELECT symbol, 'fs' AS source, period_type, period_end AS dt, field AS metric, "
        f"argMax({share_classes.own_value()}, filed) AS val, min(first_filed) AS known FROM financials_std FINAL "
        "WHERE period_end >= {s:Date} AND field IN {f:Array(String)} "
        "GROUP BY symbol, period_type, period_end, field\n"
        "UNION ALL\n"
        # Filtered before 'fs' AS source is selected: the alias would shadow
        # the table's own `source` in the WHERE.
        "SELECT symbol, 'fs' AS source, 'instant' AS period_type, ipo AS dt, field AS metric, "
        "val, ipo AS known FROM (\n"
        "  SELECT symbol, period_end AS ipo, field, argMax(value, as_of) AS val "
        "FROM prospectus_financials FINAL\n"
        "  WHERE period_type = 'instant' AND period_end = ipo_date "
        "AND startsWith(source, '424B4 as adjusted')\n"
        "    AND period_end >= {s:Date} AND field IN {f:Array(String)}\n"
        "    AND symbol IN (SELECT symbol FROM financials_std "
        "WHERE startsWith(tag, 'prospectus:'))\n"
        "  GROUP BY symbol, period_end, field)"
    )


def _fs_facts(ch, since: date, fields: list[str]) -> pl.DataFrame:  # pragma: no cover - db
    return _frame(ch, share_classes.with_covers(ch, fs_facts_sql()), {"s": since, "f": fields})


def _facts(frames: list[pl.DataFrame]) -> pl.DataFrame:
    return pl.concat(frames, how="vertical_relaxed").rename({"val": "value"}).with_columns(
        *(pl.col(c).cast(pl.Utf8) for c in ("symbol", "source", "period_type", "metric")),
        pl.col("dt").cast(pl.Date), pl.col("known").cast(pl.Date), pl.col("value").cast(pl.Float64))


def _split_actions(ch) -> pl.DataFrame:  # pragma: no cover - db
    return _frame(ch,
        "SELECT symbol, dt, any(amount) AS ratio FROM corporate_actions FINAL "
        "WHERE kind = 'split' AND amount > 0 GROUP BY symbol, dt").cast(ACTIONS_SCHEMA, strict=False)


def load_returns_store(ch, since: date) -> Store:
    """Only what `Store.returns` reads: the filed share counts, month-end
    closes, splits and IEX jumps. The market snapshot wants volatility, and
    `load_store` read every ratio, statement field, guidance range, profile
    and ADR ratio besides."""
    return Store(facts=_facts([_fs_facts(ch, since, SHARE_FIELDS)]), sic={},
                 guidance=pl.DataFrame(schema=GUIDANCE_SCHEMA),
                 monthly=P.load_monthly(ch, since - timedelta(days=400)),
                 **dict(zip(("jumps", "iex_months"), P.load_jumps(ch, since - timedelta(days=400)))),
                 actions=_split_actions(ch))


def load_store(ch, since: date) -> Store:  # pragma: no cover - db
    fs = _fs_facts(ch, since, FS_FIELDS)
    mv = _frame(ch,
        "SELECT symbol, 'mv' AS source, period_type, dt, metric, "
        "argMax(value, ingested_at) AS val, dt AS known FROM metric_values "
        "WHERE dt >= {s:Date} AND metric IN {m:Array(String)} AND isFinite(value) "
        "GROUP BY symbol, period_type, dt, metric",
        {"s": since, "m": list(RATIO_METRICS) + BASELINE_METRICS})
    # The SIC each classification reads: the filed code, except for the listed
    # non-lenders filing under a lender code (ingest/sic_overrides.yaml).
    sic = sic_overrides.effective_sics(ch.query(
        "SELECT symbol, any(sic), any(cik) FROM company_profiles FINAL GROUP BY symbol").result_rows)
    g = _frame(ch,
        "SELECT symbol, filed, metric, scope, period_end, unit, low, high FROM company_guidance FINAL "
        "WHERE metric IN ('revenue', 'revenue_growth') AND basis = '' AND scope = 'year'")
    adr = dict(ch.query("SELECT symbol, argMax(ratio, filed) FROM adr_ratios FINAL WHERE ratio > 0 "
                        "GROUP BY symbol").result_rows)
    return Store(facts=_facts([fs, mv]), sic={k: v or "" for k, v in sic.items()},
                 guidance=g.cast(GUIDANCE_SCHEMA, strict=False),
                 monthly=P.load_monthly(ch, since - timedelta(days=400)),
                 **dict(zip(("jumps", "iex_months"), P.load_jumps(ch, since - timedelta(days=400)))),
                 actions=_split_actions(ch),
                 adr={k: float(v) for k, v in adr.items()})


def _visible(store: Store, as_of: date, lag: int) -> pl.DataFrame:
    f = store.facts
    return f.filter(
        ((pl.col("source") == "fs") & (pl.col("known") <= as_of))
        | ((pl.col("source") == "mv") & (pl.col("dt") <= as_of - timedelta(days=lag)))
    ).filter(pl.col("dt") > as_of - timedelta(days=STALE_DAYS + 400))


#: How old a trailing year's latest quarter may be, and how far its four
#: quarters may spread. The lookback is their sum: at 400 days a latest quarter
#: 127 days old lost its first one, and every filer fell back to its fiscal
#: year in the weeks before its next 10-Q (GRAIL, 4 November 2026).
TTM_MAX_AGE_DAYS = 200
TTM_MAX_SPAN_DAYS = 300


def _ttm(v: pl.DataFrame, metric: str, cutoff: date, name: str) -> pl.DataFrame:
    """Four consecutive quarters ending within 200 days of `cutoff`, else the
    latest fiscal year within 460 days."""
    q = (v.filter((pl.col("metric") == metric) & (pl.col("period_type") == "quarterly")
                  & (pl.col("dt") <= cutoff)
                  & (pl.col("dt") > cutoff - timedelta(days=TTM_MAX_AGE_DAYS + TTM_MAX_SPAN_DAYS)))
         .sort("dt", descending=True).group_by("symbol", maintain_order=True).head(4)
         .group_by("symbol").agg(pl.col("value").sum().alias(name), pl.col("dt").max().alias(f"{name}_end"),
                                 pl.col("dt").min().alias("_first"), pl.len().alias("_n"))
         .filter((pl.col("_n") == 4)
                 & ((pl.col(f"{name}_end") - pl.col("_first")).dt.total_days() <= TTM_MAX_SPAN_DAYS)
                 & ((pl.lit(cutoff) - pl.col(f"{name}_end")).dt.total_days() <= TTM_MAX_AGE_DAYS))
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


def _quarter_growth(v: pl.DataFrame, cutoff: date, metric: str = "revenue",
                    name: str = "rev_growth_q") -> pl.DataFrame:
    q = v.filter((pl.col("metric") == metric) & (pl.col("period_type") == "quarterly")
                 & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=200)))
    last = q.sort("dt").group_by("symbol").agg(pl.col("dt").last().alias("q0"), pl.col("value").last().alias("r0"))
    prev = v.filter((pl.col("metric") == metric) & (pl.col("period_type") == "quarterly")).select(
        "symbol", pl.col("dt").alias("qa"), pl.col("value").alias("ra"))
    j = last.join(prev, on="symbol").filter(
        ((pl.col("q0") - pl.col("qa")).dt.total_days() - 365).abs() <= 24)
    return (j.sort("qa").group_by("symbol").agg(pl.col("r0").last(), pl.col("ra").last(), pl.col("q0").last())
            .with_columns(pl.when(pl.col("ra") > 0).then(pl.col("r0") / pl.col("ra") - 1).alias(name))
            .select("symbol", name))


def _guided(store: Store, v: pl.DataFrame, cutoff: date) -> pl.DataFrame:
    # A fiscal year still open on the date: guidance for one that has ended is a
    # forecast of a past year, not forward growth (FLNC on 13 Oct 2026, FY to 30 Sep).
    g = store.guidance.filter((pl.col("filed") <= cutoff) & (pl.col("period_end") > cutoff))
    if g.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, "guided_growth": pl.Float64})
    # The soonest open year, at its newest filing: FLNC guided $3.4B, then cut to
    # $3.0B and $2.4B, and the first figure had stood in for all three.
    g = g.sort(["period_end", "filed"], descending=[False, True]).group_by("symbol").agg(pl.all().first())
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


#: The universe: a company of at least this many assets ...
MIN_ASSETS = 50e6
#: ... at a resellable price of at least $1 where one is on file.
MIN_PRICE = 1.0


def _splits_between(store: Store, keys: pl.DataFrame) -> pl.DataFrame:
    """The product of splits after a share count's period end `t` up to the
    price's month `mo`: those the monthly series confirmed, and any
    corporate_actions split in a month the series did not catch."""
    rets, _ = store.returns()
    conf = rets.filter(pl.col("split") != 1.0).select("symbol", pl.col("mo").alias("smo"), pl.col("split").alias("k"))
    ca = (store.actions.select("symbol", pl.col("dt").dt.month_end().alias("smo"), pl.col("ratio").alias("k"))
          .join(conf.select("symbol", "smo"), on=["symbol", "smo"], how="anti"))
    every = pl.concat([conf, ca], how="vertical_relaxed")
    hit = (keys.join(every, on="symbol").filter((pl.col("smo") > pl.col("t")) & (pl.col("smo") <= pl.col("mo")))
           .group_by("symbol").agg(pl.col("k").log().sum().exp().alias("s")))
    return keys.select("symbol").join(hit, on="symbol", how="left").with_columns(pl.col("s").fill_null(1.0))


def _annual_pair(v: pl.DataFrame, cutoff: date, a: str, b: str, na: str, nb: str) -> pl.DataFrame:
    """Two annual figures of the same, latest fiscal year both are filed for."""
    ann = v.filter((pl.col("period_type") == "annual") & pl.col("metric").is_in([a, b])
                   & (pl.col("dt") <= cutoff) & (pl.col("dt") > cutoff - timedelta(days=STALE_DAYS)))
    if ann.is_empty():
        return pl.DataFrame(schema={"symbol": pl.Utf8, na: pl.Float64, nb: pl.Float64})
    w = ann.pivot(on="metric", index=["symbol", "dt"], values="value", aggregate_function="last")
    for m in (a, b):
        if m not in w.columns:
            w = w.with_columns(pl.lit(None, dtype=pl.Float64).alias(m))
    return (w.drop_nulls([a, b]).sort("dt").group_by("symbol")
            .agg(pl.col(a).last().alias(na), pl.col(b).last().alias(nb)))


def _insurer_exprs() -> list[pl.Expr]:
    """An insurer's own measures. Its revenue is net of reinsurance and moves with
    it, so growth is read from premiums: gross written where filed, else net
    earned (Lemonade, 2026: revenue +65%, gross earned premium +32%)."""
    eq = pl.col("stockholders_equity")
    same = pl.col("claims_incurred_net_t_end") == pl.col("premiums_earned_net_t_end")
    gross = pl.when(pl.col("premiums_written_gross_p") > 0).then(
        pl.col("premiums_written_gross_t") / pl.col("premiums_written_gross_p") - 1)
    net = pl.when(pl.col("premiums_earned_net_p") > 0).then(
        pl.col("premiums_earned_net_t") / pl.col("premiums_earned_net_p") - 1)
    liquid = (pl.col("cash_and_equivalents").fill_null(0) + pl.col("short_term_investments").fill_null(0)
              + pl.col("investments").fill_null(0))
    return [
        pl.coalesce(gross, net).alias("premium_growth"),
        # Claims and premiums of the same period: TTM when both end together, else the
        # latest fiscal year both filed (LMND files claims only annually: a year's
        # claims over another twelve months of premiums read 44% for 66%).
        pl.when(same & (pl.col("premiums_earned_net_t") > 0))
        .then(pl.col("claims_incurred_net_t") / pl.col("premiums_earned_net_t"))
        .when(pl.col("_pa") > 0).then(pl.col("_ca") / pl.col("_pa")).alias("loss_ratio"),
        pl.when(eq > 0).then(pl.coalesce("premiums_written_net_t", "premiums_earned_net_t") / eq).alias("premium_leverage"),
        pl.when(eq > 0).then(pl.col("claims_reserves") / eq).alias("reserves_to_equity"),
        pl.when(pl.col("claims_reserves") > 0).then(liquid / pl.col("claims_reserves")).alias("liquidity_to_reserves"),
        pl.when(eq > 0).then(pl.col("net_income_t") / eq).alias("roe"),
        pl.when(same & (pl.col("premiums_earned_net_t") > 0) & (pl.col("premiums_earned_net_p") > 0))
        .then(pl.col("claims_incurred_net_t") / pl.col("premiums_earned_net_t")
              - pl.col("claims_incurred_net_p") / pl.col("premiums_earned_net_p")).alias("loss_ratio_change"),
    ]


def features_at(store: Store, as_of: date, ratio_lag_days: int) -> pl.DataFrame:
    v = _visible(store, as_of, ratio_lag_days)
    # Every company the store holds gets a row, even before any of its figures are visible.
    syms = pl.DataFrame({"symbol": sorted(set(store.facts["symbol"]) | set(store.monthly["symbol"]))},
                        schema={"symbol": pl.Utf8})
    ttm = {m: _ttm(v, m, as_of, f"{m}_t") for m in FLOW_FIELDS}
    prem_prior = {m: _ttm_year_before(v, m, ttm[m].select("symbol", pl.col(f"{m}_t_end").alias("end"),
                                                               pl.col(f"{m}_t_kind").alias("kind")), f"{m}_p")
                  for m in ("premiums_written_gross", "premiums_earned_net", "claims_incurred_net")}
    rev_prior = _ttm_year_before(v, "revenue", ttm["revenue"].select(
        "symbol", pl.col("revenue_t_end").alias("end"), pl.col("revenue_t_kind").alias("kind")), "rev_p")
    bal = _latest(v.filter(pl.col("source") == "fs"), BALANCE_FIELDS, as_of)
    ratios = _latest(v.filter(pl.col("source") == "mv"), list(RATIO_METRICS) + BASELINE_METRICS, as_of)
    px_now = P.price_at(store.monthly, as_of).select("symbol", pl.col("px").alias("price"), pl.col("mo").alias("px_mo"),
                                                       pl.col("src").alias("price_source"))
    sh = _shares_at(v, as_of)
    keyed = sh.join(px_now, on="symbol").select("symbol", "t", pl.col("px_mo").alias("mo"))
    rets, mkt = store.returns()
    # A pending split between the share count and the price: value the count at the close before it.
    pend = (keyed.join(rets.filter(pl.col("pending")).select("symbol", pl.col("mo").alias("pmo"), "prev_px"),
                       on="symbol")
            .filter((pl.col("pmo") > pl.col("t")) & (pl.col("pmo") <= pl.col("mo")))
            .sort("pmo").group_by("symbol").agg(pl.col("prev_px").first().alias("_ref_px")))
    size = (sh.join(px_now, on="symbol").join(_splits_between(store, keyed), on="symbol", how="left")
            .join(pend, on="symbol", how="left")
            .with_columns(pl.col("symbol").replace_strict(store.adr, default=1.0, return_dtype=pl.Float64).alias("_adr"))
            .select("symbol", (pl.coalesce("_ref_px", "price") * pl.col("shares") * pl.col("s") / pl.col("_adr"))
                    .alias("mcap")))
    f = syms
    for t in ttm.values():
        f = f.join(t, on="symbol", how="left")
    for t in prem_prior.values():
        f = f.join(t, on="symbol", how="left")
    f = f.join(_annual_pair(v, as_of, "claims_incurred_net", "premiums_earned_net", "_ca", "_pa"), on="symbol", how="left")
    f = (f.join(rev_prior, on="symbol", how="left").join(bal, on="symbol", how="left")
         .join(ratios, on="symbol", how="left").join(size, on="symbol", how="left")
         .join(px_now, on="symbol", how="left")
         .join(_quarter_growth(v, as_of), on="symbol", how="left")
         .join(_quarter_growth(v, as_of, "premiums_written_gross", "_pq_gross"), on="symbol", how="left")
         .join(_quarter_growth(v, as_of, "premiums_earned_net", "_pq_net"), on="symbol", how="left")
         .join(P.price_features(rets, as_of, mkt), on="symbol", how="left")
         .join(P.momentum_features(rets, as_of, mkt), on="symbol", how="left")
         .join(_guided(store, v, as_of), on="symbol", how="left"))
    gp = pl.coalesce(pl.col("gross_profit_t"), pl.col("revenue_t") - pl.col("cost_of_revenue_t"))
    f = f.with_columns(gp.alias("gp_t"),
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
        # TTM, as the fair value reads it: the latest quarter alone swings (FLNC 5.1% vs 9.3%).
        pl.when(pl.col("revenue_t") > 0).then(pl.col("gp_t") / pl.col("revenue_t")).alias("gross_margin"),
        (pl.col("roic") - ROIC_HURDLE).alias("roic_spread"),
        pl.when(pl.col("total_assets") > 0).then(pl.col("gp_t") / pl.col("total_assets")).alias("gp_assets"),
        (pl.col("accrual_ratio") / 100).alias("accrual_ratio"),
        pl.col("piotroski_f_score").alias("piotroski"),
        pl.col("beneish_m_score").alias("beneish"),
        pl.col("altman_z_double_prime").alias("altman_zpp"),
        (pl.col("total_shareholder_return_payout") / 100).alias("payout"),
        pl.when(mta > 0).then(pl.col("net_income_t") / mta).alias("nimta"),
        pl.when(mta > 0).then(pl.col("total_liabilities") / mta).alias("tlmta"),
        # Cash and short-term investments, as Campbell, Hilscher & Szilagyi define
        # it: cash alone read Astera Labs' $1.38bn of liquidity as $0.21bn.
        pl.when(mta > 0).then(pl.when(pl.col("cash_and_equivalents").is_not_null()
                                      | pl.col("short_term_investments").is_not_null())
                              .then(pl.col("cash_and_equivalents").fill_null(0)
                                    + pl.col("short_term_investments").fill_null(0)) / mta).alias("cashmta"),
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
        # Filings define the universe; the price floor applies only where a resellable price exists.
        ((pl.col("total_assets") >= MIN_ASSETS) & (pl.col("price").is_null() | (pl.col("price") >= MIN_PRICE)))
        .fill_null(False).alias("in_universe"),
        ((pl.col("mcap") >= 500e6) & (pl.col("price") >= 2.0)).fill_null(False).alias("in_value_universe"),
        lender.alias("is_lender"),
        sic_col.str.starts_with("63").alias("is_insurer"),
        *_insurer_exprs(),
        pl.max_horizontal("revenue_t_end", "net_income_t_end").cast(pl.Utf8).alias("period_end"),
    )
    # A loss ratio reads only for property-casualty, surety and title carriers;
    # life and health insurers pay out most of their premium by design. Their
    # reserves are policy reserves, not the claims line either (AFL's claims
    # reserves were 1.7% of its equity).
    pc = pl.col("sic").str.slice(0, 4).is_in(PC_SIC)
    out = out.with_columns(*[pl.when(pc).then(pl.col(c)).alias(c) for c in
                             ("loss_ratio", "loss_ratio_change", "reserves_to_equity", "liquidity_to_reserves")])
    # An insurer's growth inputs are its premiums: its revenue is net of reinsurance
    # and moves with it, and its revenue guidance is the same distorted line.
    ins = pl.col("is_insurer") & pl.col("premium_growth").is_not_null()
    # A carrier filing premiums only annually (Allstate) takes its quarter from revenue.
    pq = pl.coalesce("_pq_gross", "_pq_net", "rev_growth_q")
    out = out.with_columns(
        pl.when(ins).then(pl.col("premium_growth")).otherwise(pl.col("rev_growth_ttm")).alias("rev_growth_ttm"),
        pl.when(ins).then(pq).otherwise(pl.col("rev_growth_q")).alias("rev_growth_q"),
        pl.when(ins).then(None).otherwise(pl.col("guided_growth")).alias("guided_growth"),
        ins.fill_null(False).alias("growth_on_premiums"),
    ).with_columns(
        pl.when(ins).then(pl.col("rev_growth_q") - pl.col("rev_growth_ttm")).otherwise(pl.col("rev_accel")).alias("rev_accel"))
    return out.drop("_big", "_pq_gross", "_pq_net", "_ca", "_pa")
