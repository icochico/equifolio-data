"""Price-to-tangible-book justified by ROTE, fitted across each cohort daily.

A bank, lender or broker is valued on its balance sheet: in the 2011-2025
backtest log(P/TB) regressed on ROTE across the pooled 60-62 cohort ranked
12-month returns at IC 0.102 (t 5.9) against the multiples model's 0.045.
Life insurers fit on book excluding AOCI; P&C carriers add the loss ratio.
Spec: equifolio-api docs/superpowers/specs/2026-10-16-book-value-lens-design.md.
"""
from __future__ import annotations

import math
from datetime import date

from src.ingest import sic_overrides

#: A cohort with fewer investable members on the day is not fitted.
MIN_COHORT = 30
#: The fit is estimated on members worth at least this, then applied to all:
#: across every priced filer the micro-caps (trading near book, noisy returns)
#: flattened the slope from 1.28 to 0.58 and valued JPM at $193 against $331;
#: in the backtest the lens put banks above $50bn 27% below their price.
FIT_MIN_MCAP = 2e9
ROTE_CLIP = (-0.5, 0.8)
LOSS_CLIP = (0.2, 1.5)


def cohort_of(sic: str | None) -> str:
    """'bank' (SIC 6000-6299), 'life' (6311), 'pc' (6320-6399), or ''."""
    try:
        n = int(str(sic).strip())
    except (TypeError, ValueError):
        return ""
    if 6000 <= n <= 6299:
        return "bank"
    if n == 6311:
        return "life"
    if 6320 <= n <= 6399:  # 6411 is brokers and agents, not insurers
        return "pc"
    return ""


def tangible_common(equity, preferred, goodwill, intangibles) -> float | None:
    """Equity less preferred stock, goodwill and intangibles; a missing line is
    zero. None when nothing tangible is left for the common."""
    if equity is None:
        return None
    tce = equity - (preferred or 0.0) - (goodwill or 0.0) - (intangibles or 0.0)
    return tce if tce > 0 else None


#: How long a filed preferred-stock figure stands in for a balance sheet that
#: omits the line.
PREFERRED_CARRY_DAYS = 400


def carry_preferred(bal: dict) -> None:
    """Give each balance sheet without a preferred-stock line the latest earlier
    filed figure within PREFERRED_CARRY_DAYS (in place). Bank of America tags
    its 26.0bn of preferred in the 10-K only; read as zero, every quarter in
    between counted it as common equity. A filed zero stands: that is a
    redemption, not a gap."""
    last = None
    for pe in sorted(bal):
        v = bal[pe].get("preferred_stock")
        if v is not None:
            last = (pe, v)
        elif last is not None and (pe - last[0]).days <= PREFERRED_CARRY_DAYS:
            bal[pe]["preferred_stock"] = last[1]


def rote(ni_ttm, tce_now, tce_prior) -> float | None:
    """Trailing income to common over average tangible common equity (the
    latest alone when a year-ago figure is missing)."""
    if ni_ttm is None or not tce_now or tce_now <= 0:
        return None
    avg = (tce_now + tce_prior) / 2 if tce_prior and tce_prior > 0 else tce_now
    return ni_ttm / avg


def _ols(X: list[list[float]], y: list[float]) -> list[float] | None:
    """Least squares by the normal equations: two or three regressors over at
    most ~1,500 rows, in plain Python (the scheduler image carries no numpy)."""
    k = len(X[0])
    a = [[sum(r[i] * r[j] for r in X) for j in range(k)] + [sum(r[i] * yi for r, yi in zip(X, y))]
         for i in range(k)]
    for c in range(k):  # Gauss-Jordan with partial pivoting
        p = max(range(c, k), key=lambda r: abs(a[r][c]))
        a[c], a[p] = a[p], a[c]
        if abs(a[c][c]) < 1e-12:
            return None  # degenerate (every member alike): no fit, not a P/TB of 1
        for r in range(k):
            if r != c:
                f = a[r][c] / a[c][c]
                a[r] = [v - f * w for v, w in zip(a[r], a[c])]
    return [a[i][k] / a[i][i] for i in range(k)]


def fit(panel):
    """(symbol, justified_ptb, book_lens_resid_sd) for every fitted row.

    `panel`: symbol, cohort, price, tbvps, rote, loss_ratio, and market_cap
    when known. Per cohort, ordinary least squares of log(price / tbvps) on
    winsorised ROTE (and the loss ratio for 'pc'), estimated on the members
    worth FIT_MIN_MCAP or more and applied to every member; the fitted
    multiple is exp of the fitted value.
    """
    import polars as pl

    out = []
    base = panel.filter(pl.col("cohort").is_in(["bank", "life", "pc"])
                        & (pl.col("tbvps") > 0) & (pl.col("price") > 0)
                        & pl.col("rote").is_not_null() & pl.col("rote").is_finite()
                        & pl.col("tbvps").is_finite() & pl.col("price").is_finite())
    sized = "market_cap" in panel.columns
    for key, g in base.group_by("cohort"):
        cohort = key[0] if isinstance(key, tuple) else key
        if cohort == "pc":
            g = g.filter(pl.col("loss_ratio").is_not_null() & pl.col("loss_ratio").is_finite())
        est = g.filter(pl.col("market_cap") >= FIT_MIN_MCAP) if sized else g
        if est.height < MIN_COHORT:
            continue

        def design(f) -> list[list[float]]:
            rote = [min(max(r, ROTE_CLIP[0]), ROTE_CLIP[1]) for r in f["rote"].to_list()]
            if cohort != "pc":
                return [[1.0, r] for r in rote]
            loss = [min(max(x, LOSS_CLIP[0]), LOSS_CLIP[1]) for x in f["loss_ratio"].to_list()]
            return [[1.0, r, x] for r, x in zip(rote, loss)]

        X = design(est)
        y = [math.log(p / t) for p, t in zip(est["price"].to_list(), est["tbvps"].to_list())]
        beta = _ols(X, y)
        if beta is None:
            continue
        resid = [yi - sum(b * x for b, x in zip(beta, xi)) for xi, yi in zip(X, y)]
        k = len(beta)
        sd = math.sqrt(sum(e * e for e in resid) / (len(resid) - k)) if len(resid) > k else math.nan
        fitted = [math.exp(sum(b * x for b, x in zip(beta, xi))) for xi in design(g)]
        out.append(pl.DataFrame({"symbol": g["symbol"], "justified_ptb": fitted,
                                 "book_lens_resid_sd": [sd] * g.height}))
    if not out:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "justified_ptb": pl.Float64,
                                    "book_lens_resid_sd": pl.Float64})
    return pl.concat(out)


_BALANCE = ("stockholders_equity", "preferred_stock", "goodwill", "intangibles", "aoci")
_FLOWS = ("net_income", "net_income_to_common", "preferred_dividends",
          "claims_incurred_net", "premiums_earned_net")
#: Filed figures older than this describe a balance sheet that has moved on.
MAX_BALANCE_AGE_DAYS = 200
MAX_ANNUAL_AGE_DAYS = 550


def sic_sql() -> str:
    """(symbol, sic, cik) for every financial filer (filed SIC 6000-6411)."""
    return ("SELECT symbol, argMax(sic, fetched_at) AS sic, argMax(cik, fetched_at) AS cik "
            "FROM company_profiles WHERE symbol != '' "
            "GROUP BY symbol HAVING toUInt32OrZero(sic) BETWEEN 6000 AND 6411")


def sic_by_symbol(rows) -> dict[str, str]:
    """{symbol: SIC to take the cohort from} from `sic_sql` rows. A filer on
    the non-lender list (ingest/sic_overrides.yaml: bitcoin miners, crypto
    exchanges, digital-asset treasuries filing under 6199) reads its listed
    code, so it falls in no cohort and is valued like any other company."""
    return sic_overrides.effective_sics(rows)


def panel_sql(as_of: str) -> str:
    """Each financial's filed balance and flow lines, point in time: one row
    per (symbol, field, pe, period_type), the newest filing's value. `pe`,
    not `period_end`: an alias of the column's own name shadows it in WHERE."""
    fields = ", ".join(f"'{f}'" for f in _BALANCE + _FLOWS)
    return (
        "SELECT symbol, field, toString(period_end) AS pe, period_type, "
        "argMax(value, filed) AS value FROM financials_std "
        f"WHERE filed <= toDate('{as_of}') AND period_end <= toDate('{as_of}') "
        f"AND period_end > toDate('{as_of}') - INTERVAL 30 MONTH AND field IN ({fields}) "
        f"AND symbol IN (SELECT symbol FROM ({sic_sql()})) "
        "GROUP BY symbol, field, pe, period_type"
    )


def _ttm(quarters: list[tuple[date, float]], annual: list[tuple[date, float]], as_of: date) -> float | None:
    """The last four consecutive filed quarters, else the latest filed year."""
    q = sorted(quarters)[-4:]
    if len(q) == 4 and all(60 <= (b[0] - a[0]).days <= 120 for a, b in zip(q, q[1:])) \
            and (as_of - q[-1][0]).days <= MAX_BALANCE_AGE_DAYS:
        return sum(v for _, v in q)
    a = sorted(annual)
    if a and (as_of - a[-1][0]).days <= MAX_ANNUAL_AGE_DAYS:
        return a[-1][1]
    return None


def assemble(rows: list[dict], sic: dict[str, str], val, as_of: date):
    """The six snapshot columns for every financial in `val` (symbol, price,
    market_cap). The share count is the snapshot's own (market_cap / price):
    the engine's larger of diluted and cover shares, on the traded (ADS)
    basis, and NULL while a pending split is unsettled."""
    import polars as pl

    by: dict[str, dict] = {}
    for r in rows:
        d = by.setdefault(r["symbol"], {"bal": {}, "q": {}, "a": {}})
        pe = date.fromisoformat(str(r["pe"])[:10])
        if r["field"] in _BALANCE:
            d["bal"].setdefault(pe, {})[r["field"]] = r["value"]
        else:
            d["q" if r["period_type"] == "quarterly" else "a"].setdefault(r["field"], []).append((pe, r["value"]))

    shares = {s: (m / p if m and p and p > 0 else None)
              for s, p, m in val.select("symbol", "price", "market_cap").iter_rows()}
    price = dict(val.select("symbol", "price").iter_rows())
    mcap = dict(val.select("symbol", "market_cap").iter_rows())
    out = []
    for s, d in by.items():
        cohort = cohort_of(sic.get(s))
        if not cohort or s not in price:
            continue
        carry_preferred(d["bal"])
        dates = sorted(pe for pe, b in d["bal"].items() if b.get("stockholders_equity") is not None)
        if not dates or (as_of - dates[-1]).days > MAX_BALANCE_AGE_DAYS:
            continue
        now = d["bal"][dates[-1]]
        prior = next((d["bal"][pe] for pe in reversed(dates)
                      if 330 <= (dates[-1] - pe).days <= 400), None)

        def tce_of(b):
            t = tangible_common(b.get("stockholders_equity"), b.get("preferred_stock"),
                                b.get("goodwill"), b.get("intangibles"))
            if cohort == "life":
                return t - b["aoci"] if t is not None and b.get("aoci") is not None else None
            return t

        tce, tce_prior = tce_of(now), (tce_of(prior) if prior else None)
        flow = {f: _ttm(d["q"].get(f, []), d["a"].get(f, []), as_of) for f in _FLOWS}
        if flow["net_income_to_common"] is not None:
            ni, basis = flow["net_income_to_common"], "to_common"
        elif flow["net_income"] is not None and flow["preferred_dividends"] is not None:
            ni, basis = flow["net_income"] - flow["preferred_dividends"], "less_preferred"
        else:
            ni, basis = flow["net_income"], "net_income"
        sh = shares.get(s)
        loss = (flow["claims_incurred_net"] / flow["premiums_earned_net"]
                if flow["claims_incurred_net"] and flow["premiums_earned_net"] and flow["premiums_earned_net"] > 0
                else None)
        out.append({"symbol": s, "cohort": cohort, "price": price[s], "market_cap": mcap.get(s),
                    "tbvps": tce / sh if tce and sh else None,
                    "rote": rote(ni, tce, tce_prior), "rote_basis": basis if ni is not None else "",
                    "loss_ratio": loss})
    schema = {"symbol": pl.Utf8, "cohort": pl.Utf8, "price": pl.Float64, "market_cap": pl.Float64,
              "tbvps": pl.Float64,
              "rote": pl.Float64, "rote_basis": pl.Utf8, "loss_ratio": pl.Float64}
    panel = pl.DataFrame(out, schema=schema)
    fitted = fit(panel)
    return (panel.join(fitted, on="symbol", how="left")
            .select("symbol", pl.col("tbvps").alias("tbvps_common"), "rote", "rote_basis",
                    pl.col("cohort").alias("book_lens_cohort"), "justified_ptb", "book_lens_resid_sd"))


def load(ch, as_of: date, val):  # pragma: no cover - db
    """`assemble` over the live tables; `val` is the snapshot's valuation frame."""
    cols = ("symbol", "field", "pe", "period_type", "value")
    rows = [dict(zip(cols, r)) for r in ch.query(panel_sql(as_of.isoformat())).result_rows]
    sic = sic_by_symbol(ch.query(sic_sql()).result_rows)
    return assemble(rows, sic, val, as_of)
