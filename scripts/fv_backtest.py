"""Backtest the dashboard's fair value model against what the market did next.

Builds the model's inputs as they could have been known at each quarter end,
runs them through the model itself (`equifolio-api fv-batch`, the same
code the page runs), and scores the result on the following twelve months'
return in excess of SPY.

    python scripts/fv_backtest.py build  OUT_DIR
    python scripts/fv_backtest.py run    OUT_DIR  PATH_TO_API_BINARY
    python scripts/fv_backtest.py score  OUT_DIR
    python scripts/fv_backtest.py track-record OUT_DIR
    python scripts/fv_backtest.py rate-gate BASE_DIR CAND_DIR   # macro spec §6.2
    python scripts/fv_backtest.py method-gate BASE_DIR CAND_DIR # a fair-value method change
    python scripts/fv_backtest.py gap-record OUT_DIR
    python scripts/fv_backtest.py final-exam BASE_DIR CAND_DIR NAME

`track-record` prints what each verdict went on to deliver over three years,
relative to the average stock on the same date — the constants
`fair_value::track_record` in equifolio-api carries. Re-run it after any
model change.

`gap-record` prints the same by the size of the gap between fair value and
price: `fair_value::gap_record`.

`method-gate` reads no date from HOLDOUT_FROM on. A candidate that passed it sits
`final-exam` on those dates, once; the result is appended to
docs/fv_final_exams.jsonl. Models up to v31 were tuned with those dates in
view, so they are only a fair test of later ones.

What "as could have been known" means here, and where it falls short:

* Timing. A period is visible from its `first_filed` date — the earliest
  filing of any version of it, recorded at normalisation (median 44 days
  after a quarter ends). `filed` is the last restatement's, a median 404 days
  later, and would hide most recent quarters.
* Values are the latest restatement, not the figure first filed. Restatements
  are mostly reclassifications, but this is a small lookahead.
* Dividends (FV_RETURNS=total, the default). An outcome is the price return
  plus the dividends the company filed as paid, spread over the year; no
  vendor's dividend record is read. `price` leaves them out, as every record
  before 2026-12-25 did. SPY files no statements here, so its return is its
  price's: read differences between stocks, not the level against SPY.
* Survivorship. A company whose prices stop inside the forward window is
  scored on its last price, which is not its delisting return.
* Prices (FV_PRICES=resellable, the default). Entry prices and outcomes are
  the ratings' month-end closes — IEX HIST, else SEC fails-to-deliver, else
  the 13F mark — as traded, with confirmed splits taken out of the returns
  (`src/transform/ratings/prices.py`). The live fair value may read no vendor
  price, so neither may the record it quotes. A split between a share
  count's period end and the price date rescales the count. Volatility is
  the ratings' year of monthly returns, as the live snapshot reads it.
  FV_PRICES=vendor is the old path on `eod_bars`, kept to reproduce v19: its
  prices are split-adjusted back through history, and the fails-to-deliver
  print's ratio to the adjusted close gives the split factor since.
* Forward estimates (FV_FORWARD). None survives point in time. `trailing`
  (v19) uses trailing growth for company and peers alike; `forecast` (v20)
  uses the outlook filed by the date, else `revenue_forecast`'s faded rate;
  `off` drops the forward arm.
"""
from __future__ import annotations

import bisect
import json
import math
import os
import subprocess
import sys
from collections import defaultdict
from datetime import date, timedelta

import numpy as np
import pandas as pd

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

MIN_MCAP = 500e6
MIN_PRICE = 2.0
N_PEERS = 10
HORIZON = 365

FLOW_Q = ["revenue", "gross_profit", "cost_of_revenue", "operating_income", "net_income",
          "income_tax_expense", "pretax_income", "interest_expense",
          "operating_cash_flow", "capex", "sbc", "depreciation_amortization",
          "contract_liability_change"]
FLOW_A = ["revenue", "operating_cash_flow", "capex", "sbc", "interest_expense",
          "income_tax_expense", "pretax_income"]
#: The book lens's flows (transform/book_lens.py), quarterly and annual, and
#: the dividends the outcomes count (`total_returns`).
FLOW_LENS = ["dividends_paid", "net_income", "net_income_to_common", "preferred_dividends", "claims_incurred_net",
             "premiums_earned_net"]
BAL = ["stockholders_equity", "cash_and_equivalents", "short_term_investments", "total_assets",
       "total_liabilities", "current_assets", "receivables", "inventory", "goodwill",
       "intangibles", "debt_current", "debt_noncurrent", "debt_total",
       # The DCF's other claims (equifolio-api `OtherClaims`).
       "minority_interest", "preferred_stock", "pension_liability", "long_term_investments",
       "equity_method_investments",
       # The book lens: life insurers on book excluding AOCI.
       "aoci"]


def _client():
    import clickhouse_connect as cc
    return cc.get_client(
        host=os.environ.get("BACKTEST_CH_HOST", "localhost"),
        port=int(os.environ.get("CLICKHOUSE_PORT", 8123)),
        username=os.environ["CLICKHOUSE_USER"], password=os.environ["CLICKHOUSE_PASSWORD"],
        database=os.environ["CLICKHOUSE_DB"], send_receive_timeout=3600,
    )


def quarter_ends(start: date, end: date) -> list[date]:
    out, y, m = [], start.year, 3
    while True:
        d = date(y, m, 31 if m in (3, 12) else 30)
        if d > end:
            return out
        if d >= start:
            out.append(d)
        m += 3
        if m > 12:
            y, m = y + 1, 3


# ---------------------------------------------------------------- loading

def load(ch, grid: list[date], prices: bool = True):
    lo = (grid[0] - timedelta(days=6 * 365)).isoformat()
    fields = sorted(set(FLOW_Q) | set(FLOW_A) | set(FLOW_LENS) | set(BAL)
                    | {"shares_diluted", "shares_basic", "shares_convertible"})
    # One row per period: the latest restated value, visible from the first
    # filing of any version. The table keeps a row per filing date, so an
    # ungrouped read returns some periods twice and a "last four quarters"
    # can hold the same quarter twice.
    # In period-end slices: the key includes period_end, so the slices are
    # disjoint and together the same rows, and a 2011 start no longer runs
    # ClickHouse past its memory limit in one aggregation.
    parts, y0 = [], int(lo[:4])
    from src import share_classes
    own = share_classes.with_covers(ch, share_classes.own_value())
    for y in range(y0, date.today().year + 2, 3):
        a = max(lo, f"{y}-01-01")
        parts.append(ch.query_df(
            f"SELECT symbol, period_type, period_end, field, argMax({own}, filed) AS value, "
            "min(first_filed) AS known FROM financials_std FINAL "
            "WHERE period_end >= %(a)s AND period_end < %(b)s AND field IN %(f)s "
            "GROUP BY symbol, period_type, period_end, field",
            parameters={"a": a, "b": f"{y + 3}-01-01", "f": fields},
        ))
    fin = pd.concat(parts, ignore_index=True)
    fin["period_end"] = pd.to_datetime(fin["period_end"]).dt.date
    fin["known"] = pd.to_datetime(fin["known"]).dt.date
    series: dict = defaultdict(list)  # (symbol, period_type, field) -> [(end, value, known)]
    for s, pt, pe, f, v, k in fin.itertuples(index=False):
        series[(s, pt, f)].append((pe, v, k))
    if FV_BT_IPO:
        add_prospectus(ch, series, fields)
    for k in series:
        series[k].sort()
    print(f"statements: {len(fin):,} rows, {fin.symbol.nunique():,} filers", file=sys.stderr)

    sic = dict(ch.query("SELECT symbol, any(sic) FROM company_profiles FINAL WHERE sic != '' GROUP BY symbol").result_rows)
    syms = sorted(set(fin.symbol) & set(sic))
    if not prices:
        return series, sic, syms, None, None, None

    # Closes on every trading day in the 40 days up to each grid date and each
    # forward date: enough for the fails-to-deliver comparison and the lookup.
    windows = sorted({(d - timedelta(days=40), d) for d in grid}
                     | {(d + timedelta(days=HORIZON - 40), d + timedelta(days=HORIZON)) for d in grid})
    cond = " OR ".join(f"(dt BETWEEN '{a}' AND '{b}')" for a, b in windows)
    px = ch.query_df(
        f"SELECT symbol, dt, close, adj_close FROM eod_bars FINAL WHERE symbol IN %(s)s AND ({cond})",
        parameters={"s": syms + ["SPY"]},
    )
    px["dt"] = pd.to_datetime(px["dt"]).astype("datetime64[ns]")
    print(f"prices: {len(px):,} rows", file=sys.stderr)

    wk = ch.query_df(
        "SELECT symbol, toStartOfWeek(dt) AS wk, argMax(adj_close, dt) AS px FROM eod_bars FINAL "
        "WHERE symbol IN %(s)s AND dt >= %(lo)s GROUP BY symbol, wk",
        parameters={"s": syms + ["SPY"], "lo": (grid[0] - timedelta(days=760)).isoformat()},
    )
    wk["wk"] = pd.to_datetime(wk["wk"]).astype("datetime64[ns]")

    ftd_cond = " OR ".join(f"(settlement_date BETWEEN '{d - timedelta(days=35)}' AND '{d}')" for d in grid)
    ftd = ch.query_df(
        f"SELECT symbol, settlement_date, price FROM fails_to_deliver FINAL "
        f"WHERE price > 0 AND symbol IN %(s)s AND ({ftd_cond})",
        parameters={"s": syms},
    )
    ftd["settlement_date"] = pd.to_datetime(ftd["settlement_date"]).astype("datetime64[ns]")
    print(f"fails-to-deliver: {len(ftd):,} rows", file=sys.stderr)
    return series, sic, syms, px, wk, ftd


# ---------------------------------------------------------------- guidance

def load_guidance(ch) -> dict:
    """Every revenue outlook a company filed, by symbol, oldest filing first."""
    df = ch.query_df(
        "SELECT symbol, filed, metric, scope, fiscal_year, fiscal_quarter, period_end, unit, "
        "low, high, prior_low, prior_high FROM company_guidance FINAL "
        "WHERE metric IN ('revenue', 'revenue_growth') AND basis = ''")
    df["filed"] = pd.to_datetime(df["filed"]).dt.date
    df["period_end"] = pd.to_datetime(df["period_end"]).dt.date
    out: dict = defaultdict(list)
    for r in df.to_dict("records"):
        out[r["symbol"]].append(r)
    for rows in out.values():
        rows.sort(key=lambda g: g["filed"])
    print(f"guidance: {len(df):,} figures, {len(out):,} companies", file=sys.stderr)
    return out


def _year_ago(series, s, scope, end, known_by):
    """Filed revenue a year before `end`, as it was known on `known_by`.

    A quarter matches the quarter a year back within 24 days. A fiscal year
    takes the latest filed year ending 300-430 days before `end`: a guide's
    stated end and the filed year-end can sit a month apart (Aehr's fiscal
    2027 guide ends 2027-06-30, its fiscal 2026 closed 2026-05-29). Mirrors
    `_year_ago` in src/api/routes/data.py."""
    if scope != "quarter":
        years = [(pe, v) for pe, v, k in series.get((s, "annual", "revenue"), [])
                 if k <= known_by and 300 <= (end - pe).days <= 430 and v and v > 0]
        return max(years)[1] if years else None
    pts = series.get((s, "quarterly", "revenue"), [])
    target = end - timedelta(days=365)
    near = [(abs((pe - target).days), v) for pe, v, k, *until in pts
            if k <= known_by and (not until or known_by < until[0])
            and abs((pe - target).days) <= 24 and v and v > 0]
    return min(near)[1] if near else None


def _num(v):
    return None if v is None or (isinstance(v, float) and math.isnan(v)) else float(v)


def guidance_at(series, guidance, s, d):
    """The outlook the live model would read at `d`: the newest statement per
    guided period still open (ended no more than 45 days before), a fiscal
    year before a quarter, the soonest first — with the growth it implies
    over the year-ago revenue known when it was filed, and its revision."""
    rows = [g for g in guidance.get(s, ())
            if g["filed"] <= d and g["period_end"] >= d - timedelta(days=45)]
    latest = {}
    for g in rows:
        latest[(g["metric"], g["period_end"])] = g
    picks = []
    for (metric, end), g in latest.items():
        mid = (g["low"] + g["high"]) / 2
        base = None
        if metric == "revenue":
            base = _year_ago(series, s, g["scope"], end, g["filed"])
            if not base or mid <= 0:
                continue
            growth = (mid / base - 1) * 100
        else:
            growth = mid
        prev = [p for p in rows if p["metric"] == metric and p["period_end"] == end
                and p["filed"] < g["filed"]]
        plo, phi = _num(g.get("prior_low")), _num(g.get("prior_high"))
        ref = ((prev[-1]["low"] + prev[-1]["high"]) / 2 if prev
               else (plo + phi) / 2 if plo is not None and phi is not None else None)
        revision = None
        if ref is not None:
            revision = mid - ref if g["unit"] == "pct" else (mid / abs(ref) - 1 if ref > 0 else None)
        picks.append(((g["scope"] != "year", end), {
            "metric": metric, "scope": g["scope"], "fiscal_year": int(g["fiscal_year"]),
            "fiscal_quarter": int(g["fiscal_quarter"]), "period_end": str(end), "unit": g["unit"],
            "low": g["low"], "high": g["high"], "mid": mid, "revision": revision,
            "implied_growth": growth, "filed": str(g["filed"]),
            "year_ago": base if metric == "revenue" else None}))
    return min(picks, key=lambda p: p[0])[1] if picks else None


def guide_gap(inp: dict) -> float | None:
    """Points between a full-year revenue guide and the forecast in `inp`."""
    g, f = inp.get("guidance"), inp.get("forward_revenue_growth")
    if not g or g.get("scope") != "year" or f is None or g.get("implied_growth") is None:
        return None
    return abs(g["implied_growth"] - f * 100)


# ---------------------------------------------------------------- resellable prices
#
# FV_PRICES=resellable (the default) prices every entry and outcome on the
# ratings' month-end closes: IEX, else SEC fails-to-deliver, else the 13F mark,
# with confirmed splits taken out of the returns (transform/ratings/prices.py).
# The live fair value may not read a vendor's price, so neither may the record
# it quotes. FV_PRICES=vendor keeps the old eod_bars path, to reproduce v19.
FV_PRICES = os.environ.get("FV_PRICES", "resellable")
#: trailing (v19: trailing growth for company and peers), forecast (filed
#: guidance, else revenue_forecast's faded rate), off (no forward arm).
FV_FORWARD = os.environ.get("FV_FORWARD", "forecast")
ENTRY_MAX_AGE_DAYS = 45
#: Under FV_FORWARD=forecast: "0" the forecast alone; "1" a filed outlook
#: replaces it (the October 2026 test, IC 0.0388 to 0.0375); "divergent" the
#: forecast keeps the growth and the outlook rides in the inputs for the
#: app's divergence rule (FV_X_GUIDE_MODE / FV_X_GUIDE_GAP) to act on.
FV_FORECAST_GUIDANCE = os.environ.get("FV_FORECAST_GUIDANCE", "0")


def index_monthly(monthly) -> dict:
    """{symbol: (month ends, closes, sources)} from prices.MONTHLY_SCHEMA rows."""
    out = {}
    for (sym,), g in monthly.sort("symbol", "mo").group_by(["symbol"], maintain_order=True):
        out[sym] = (list(g["mo"]), list(g["px"]), list(g["src"]))
    return out


def entry_price(idx: dict, sym: str, d: date):
    """(close, source) at the latest month end on or before d, within 45 days."""
    g = idx.get(sym)
    if g is None:
        return None
    mos, px, src = g
    i = bisect.bisect_right(mos, d) - 1
    if i < 0 or (d - mos[i]).days > ENTRY_MAX_AGE_DAYS or not px[i] or px[i] <= 0:
        return None
    return px[i], src[i]


def index_returns(rets) -> dict:
    """{symbol: (month ends, cumulative split-free log return, split that month)}."""
    out = {}
    for (sym,), g in rets.sort("symbol", "mo").group_by(["symbol"], maintain_order=True):
        r = [x if x is not None and math.isfinite(x) else 0.0 for x in g["ret"]]
        out[sym] = (list(g["mo"]), list(np.cumsum(r)), list(g["split"]))
    return out


def fwd_return(idx: dict, sym: str, d: date, months: int = 12, require_full: bool = False):
    """Return over the `months` after d; a company whose prices stop inside the
    window is scored on its last one, as before (`require_full` refuses that)."""
    g = idx.get(sym)
    if g is None:
        return None
    mos, cum, _ = g
    i0 = bisect.bisect_right(mos, d) - 1
    if i0 < 0 or (d - mos[i0]).days > ENTRY_MAX_AGE_DAYS:
        return None
    end = date(d.year + (d.month - 1 + months) // 12, (d.month - 1 + months) % 12 + 1, 28)
    i1 = bisect.bisect_right(mos, end + timedelta(days=5)) - 1
    if i1 <= i0 or (require_full and (end - mos[i1]).days > ENTRY_MAX_AGE_DAYS):
        return None
    return math.exp(cum[i1] - cum[i0]) - 1


#: total: outcomes count filed dividends. price: they do not.
FV_RETURNS = os.environ.get("FV_RETURNS", "total")
#: A yearly dividend above this share of the price is a unit error (a share
#: count or currency on another basis) or a one-off return of capital.
MAX_DIVIDEND_YIELD = 0.25


def total_returns(rets, series):
    """`rets` with each month's dividends added to its log return.

    The dividend is the trailing year filed by that month, common only, over
    the market value at that month's price, a twelfth for each month since the
    symbol's previous close. Nothing is added where none is filed."""
    import polars as pl

    payers = {s for s, _, f in series if f == "dividends_paid"}
    idx = index_returns(rets.filter(pl.col("symbol").is_in(list(payers))))
    ret_of, odd = {}, 0
    for (sym,), g in rets.sort("symbol", "mo").group_by(["symbol"], maintain_order=True):
        if sym not in payers:
            continue
        prev = None
        for mo, px, r in zip(g["mo"], g["px"], g["ret"]):
            months = 0 if prev is None else (mo.year - prev.year) * 12 + mo.month - prev.month
            prev = mo
            if not months or r is None or not math.isfinite(r) or not px or px <= 0:
                continue
            paid = ttm(series, sym, "dividends_paid", mo)
            sh, sh_end = latest(series, sym, "shares_diluted", mo)
            if not paid or not sh or sh <= 0:
                continue
            common = abs(paid) - abs(ttm(series, sym, "preferred_dividends", mo) or 0.0)
            y = common / (sh * splits_between(idx, sym, sh_end, mo) * px)
            if y > MAX_DIVIDEND_YIELD:
                odd += 1
            elif y > 0:
                ret_of[(sym, mo)] = r + math.log1p(y / 12 * min(months, 12))
    print(f"dividends: {len(ret_of):,} months of {len(payers):,} payers; {odd:,} left out as impossible yields",
          file=sys.stderr)
    if not ret_of:
        return rets
    add = pl.DataFrame([(s, m, v) for (s, m), v in ret_of.items()],
                       schema={"symbol": pl.Utf8, "mo": pl.Date, "_t": pl.Float64}, orient="row")
    return (rets.join(add, on=["symbol", "mo"], how="left", maintain_order="left")
            .with_columns(pl.coalesce("_t", "ret").alias("ret")).drop("_t"))


def splits_between(idx: dict, sym: str, a, b) -> float:
    """Product of the confirmed splits in the months after a, up to b."""
    g = idx.get(sym)
    if g is None or a is None:
        return 1.0
    mos, _, split = g
    f = 1.0
    for m, k in zip(mos, split):
        if a < m <= b and k and k > 0:
            f *= k
    return f


def with_forward(inp: dict, mode: str, own, peers: list) -> dict:
    """The input set under FV_FORWARD: `own` and `peers` are the forward growth
    rates for the company and, in order, its peer_forward entries."""
    if mode == "off":
        return dict(inp, forward_revenue_growth=None, peer_forward=[])
    if mode == "forecast":
        pf = [dict(p, revenue_growth=g) for p, g in zip(inp["peer_forward"], peers)]
        return dict(inp, forward_revenue_growth=own, peer_forward=pf)
    return inp


def load_resellable(ch, lo: date, series) -> tuple:  # pragma: no cover - db
    """Month-end closes, their split-free returns and the split ratios on file."""
    import polars as pl

    from src.transform.ratings import prices as P
    from src.transform.ratings.features import ACTIONS_SCHEMA

    monthly = P.load_monthly(ch, lo)
    jumps, iex_months = P.load_jumps(ch, lo)
    actions = pl.from_arrow(ch.query_arrow(
        "SELECT symbol, dt, any(amount) AS ratio FROM corporate_actions FINAL "
        "WHERE kind = 'split' AND amount > 0 GROUP BY symbol, dt")).cast(ACTIONS_SCHEMA, strict=False)
    sh = pl.DataFrame([(s, pe, v) for (s, pt, f), pts in series.items()
                       if f == "shares_diluted" for pe, v, _k in pts if v],
                      schema={"symbol": pl.Utf8, "dt": pl.Date, "shares": pl.Float64}, orient="row")
    sh = sh.group_by("symbol", "dt").agg(pl.col("shares").max())
    rets = P.split_returns(monthly, sh, actions, jumps, iex_months)
    print(f"resellable monthly closes: {monthly.height:,}; returns {rets.height:,}", file=sys.stderr)
    return monthly, rets


# ---------------------------------------------------------------- per-date pieces

def split_factors(px: pd.DataFrame, ftd: pd.DataFrame, d: date) -> dict[str, float]:
    """Unadjusted / adjusted close at `d`, per symbol, from fails-to-deliver.

    A fail settling on day s carries the unadjusted close of the trading day
    before s. Its ratio to the vendor's adjusted close that day is the product
    of every split since. The median over the prior five weeks absorbs the odd
    stale print; a factor within 3% of one is one.
    """
    ts = pd.Timestamp(d)
    f = ftd[(ftd.settlement_date > ts - pd.Timedelta(days=35)) & (ftd.settlement_date <= ts)]
    p = px[(px.dt > ts - pd.Timedelta(days=40)) & (px.dt <= ts)][["symbol", "dt", "close"]]
    if f.empty or p.empty:
        return {}
    f = f.assign(prev=f.settlement_date - pd.Timedelta(days=1)).sort_values("prev")
    p = p.sort_values("dt")
    m = pd.merge_asof(f, p, left_on="prev", right_on="dt", by="symbol", direction="backward",
                      tolerance=pd.Timedelta(days=5))
    m = m[m.close > 0]
    r = (m.price / m.close).groupby(m.symbol).median()
    out = {}
    for s, v in r.items():
        if not math.isfinite(v) or v <= 0:
            continue
        out[s] = 1.0 if abs(v - 1) < 0.03 else float(v)
    return out


def last_close(px_by_sym: dict, sym: str, ts: pd.Timestamp, back_days: int = 7):
    rows = px_by_sym.get(sym)
    if rows is None:
        return None
    dts, closes, adjs = rows
    i = bisect.bisect_right(dts, ts) - 1
    if i < 0 or (ts - dts[i]).days > back_days:
        return None
    return closes[i], adjs[i], dts[i]


def betas(wk: pd.DataFrame, d: date) -> dict[str, float]:
    ts = pd.Timestamp(d)
    w = wk[(wk.wk > ts - pd.Timedelta(days=735)) & (wk.wk <= ts)]
    piv = w.pivot(index="wk", columns="symbol", values="px").sort_index()
    ret = piv.pct_change(fill_method=None).iloc[1:]
    if "SPY" not in ret:
        return {}
    m = ret["SPY"]
    out = {}
    var = m.var()
    for s in ret.columns:
        if s == "SPY":
            continue
        pair = pd.concat([ret[s], m], axis=1).dropna()
        if len(pair) < 52:
            continue
        c = pair.iloc[:, 0].cov(pair.iloc[:, 1])
        out[s] = float(c / pair.iloc[:, 1].var()) if var else None
    return out


def _known(rows, d: date):
    """(end, value) for periods first filed on or before d, newest first. A row
    may carry a fourth element, the date it stops counting (a prospectus
    figure: when the XBRL version is filed, or a year after the IPO)."""
    i = bisect.bisect_right(rows, (d, math.inf, date.max))
    return [(e, v) for e, v, k, *until in reversed(rows[:i]) if k <= d and (not until or d < until[0])]


#: FV_BT_IPO=1 lets a company that listed by IPO less than a year before the
#: as-of date use its prospectus's statements and its 10-Qs' year-to-date
#: flows where its XBRL has none (src/transform/prospectus_financials.py), as
#: /v1/fundamentals does.
FV_BT_IPO = os.environ.get("FV_BT_IPO", "0") != "0"


def add_prospectus(ch, series, fields) -> None:  # pragma: no cover - db
    """Merge prospectus rows into `series`, each visible from its filing and
    until the earlier of the XBRL figure for the same period being filed and
    the end of the listing's first year."""
    from src.transform.listings import IPO_WINDOW_DAYS

    df = ch.query_df(
        "SELECT symbol, period_type, period_end, field, argMax(value, filed) AS value, "
        "min(first_filed) AS known, any(ipo_date) AS ipo FROM prospectus_financials FINAL "
        "WHERE field IN %(f)s GROUP BY symbol, period_type, period_end, field",
        parameters={"f": fields})
    n = 0
    for sym, pt, pe, f, v, k, ipo in df.itertuples(index=False):
        pe, k, ipo = pd.Timestamp(pe).date(), pd.Timestamp(k).date(), pd.Timestamp(ipo).date()
        key_pt = "quarterly" if pt == "instant" else pt
        until = ipo + timedelta(days=IPO_WINDOW_DAYS)
        filed = [kk for e, _, kk, *_ in series.get((sym, key_pt, f), []) if e == pe]
        if pt == "instant":
            filed += [kk for e, _, kk, *_ in series.get((sym, "annual", f), []) if e == pe]
        if filed:
            until = min(until, min(filed))
        if k < until:
            series[(sym, key_pt, f)].append((pe, v, k, until))
            n += 1
    print(f"prospectus: {n:,} rows", file=sys.stderr)


def ttm(series, s, f, d):
    """Trailing twelve months at d, from filed figures only.

    Four consecutive known quarters where they exist. Many filers never filed
    a separate fourth quarter, so otherwise the year is rolled forward: the
    latest fiscal year, plus the quarters filed since it, less the same
    quarters a year before. Failing that, the fiscal year itself.
    """
    q = _known(series.get((s, "quarterly", f), []), d)
    q4 = q[:4]
    if (len(q4) == 4 and (d - q4[0][0]).days <= 200
            and all(70 <= (a - b).days <= 110 for (a, _), (b, _) in zip(q4, q4[1:]))):
        return sum(v for _, v in q4)
    a = _known(series.get((s, "annual", f), []), d)
    if not a or (d - a[0][0]).days > 460:
        return None
    fy_end, fy_val = a[0]
    rolled = None
    since = [(e, v) for e, v in q if (e - fy_end).days > 20]
    prior = []
    for e, _ in since:
        match = [v for pe, v in q if abs((e - pe).days - 364) <= 20]
        if not match:
            break
        prior.append(match[0])
    else:
        if since:
            rolled = (since[0][0], fy_val + sum(v for _, v in since) - sum(prior))
    # The same from year-to-date figures (src/api/ttm.py): FY + YTD - YTD a
    # year earlier, where a new filer's quarters cannot be had.
    for months in (6, 9):
        y = _known(series.get((s, f"ytd{months}", f), []), d)
        for e, v in y:
            if not (fy_end < e and abs((e - fy_end).days - months * 30.44) <= 20):
                continue
            p = [pv for pe, pv in y if abs((e - pe).days - 364) <= 20]
            if p and (rolled is None or e > rolled[0]):
                rolled = (e, fy_val + v - p[0])
    return rolled[1] if rolled else fy_val


def ttm_prior(series, s, f, d):
    """The same figure a year earlier."""
    return ttm(series, s, f, d - timedelta(days=365))


def latest(series, s, f, d):
    for pt in ("quarterly", "annual"):
        k = _known(series.get((s, pt, f), []), d)
        if k and (d - k[0][0]).days <= 400:
            return k[0][1], k[0][0]
    return None, None


def annual(series, s, f, d, n=5):
    return _known(series.get((s, "annual", f), []), d)[:n]


def effective_tax(t, p):
    if t is not None and p is not None and p > 0 and math.isfinite(t):
        return min(max(t / p, 0.0), 0.35)
    return 0.21


#: Mirrors `fair_value::detect_one_off` in equifolio-api. FV_ONE_OFF=0 builds
#: the inputs without it, for an A/B.
ONE_OFF = os.environ.get("FV_ONE_OFF", "1") != "0"
ONE_OFF_VS_OPERATING, ONE_OFF_VS_REVENUE, ONE_OFF_CASH_COVER = 0.5, 0.05, 0.8


def one_off(series, s, d, rev, tax):
    """The trailing year's change in non-operating income, if material.

    (after_tax, cash): what comes off net income and off free cash flow.
    """
    now = {f: ttm(series, s, f, d) for f in
           ("pretax_income", "operating_income", "interest_expense", "operating_cash_flow",
            "depreciation_amortization")}
    pri = {f: ttm_prior(series, s, f, d) for f in now}
    if None in (now["pretax_income"], now["operating_income"], pri["pretax_income"],
                pri["operating_income"]) or not rev or rev <= 0:
        return None
    non_op = now["pretax_income"] - now["operating_income"] + abs(now["interest_expense"] or 0)
    prior = pri["pretax_income"] - pri["operating_income"] + abs(pri["interest_expense"] or 0)
    # As fair_value::detect_one_off: the prior year is the baseline only on the
    # side of zero the change points away from (Arm's interest income read as a
    # gain against a year that carried a one-off loss).
    baseline = max(prior, 0.0) if non_op >= prior else min(prior, 0.0)
    delta = non_op - baseline
    floor = max(ONE_OFF_VS_OPERATING * abs(now["operating_income"]), ONE_OFF_VS_REVENUE * abs(rev))
    if not math.isfinite(delta) or abs(delta) <= floor:
        return None
    after_tax = delta * (1 - min(max(tax, 0.0), 0.35))
    move = 0.0
    if now["operating_cash_flow"] is not None and pri["operating_cash_flow"] is not None:
        ebitda = now["operating_income"] + (now["depreciation_amortization"] or 0)
        ebitda_p = pri["operating_income"] + (pri["depreciation_amortization"] or 0)
        move = now["operating_cash_flow"] - pri["operating_cash_flow"] - (ebitda - ebitda_p)
    cash = after_tax if after_tax > 0 and move >= ONE_OFF_CASH_COVER * after_tax else 0.0
    return after_tax, cash


# ---------------------------------------------------------------- book lens

FV_BOOK_LENS = os.environ.get("FV_BOOK_LENS", "0") != "0"


def _bal_at(series, s, f, d, max_age=200):
    """(end, value) of the newest known balance line at d, both period types."""
    k = sorted(_known(series.get((s, "quarterly", f), []), d) + _known(series.get((s, "annual", f), []), d),
               reverse=True)
    return k[0] if k and (d - k[0][0]).days <= max_age else (None, None)


def _bal_on(series, s, f, d, end):
    for e, v in _known(series.get((s, "quarterly", f), []), d) + _known(series.get((s, "annual", f), []), d):
        if e == end:
            return v
    return None


def lens_rows(series, sic, d, rows, skip=frozenset()):
    """book_lens.fit's panel at d (symbol, cohort, price, tbvps, rote,
    loss_ratio), as `book_lens.assemble` builds it live: the share count is
    market cap over price, ROTE on income to common over average TCE.
    `skip`: ADS listings, whose ordinary-share count the harness cannot put
    on the traded basis."""
    import polars as pl

    from src.transform import book_lens as BL

    out = []
    for s, r in rows.items():
        cohort = BL.cohort_of(sic.get(s))
        if not cohort or s in skip or not r.get("price") or not r.get("mcap"):
            continue
        end, eq = _bal_at(series, s, "stockholders_equity", d)
        if eq is None:
            continue
        line = lambda f, e: _bal_on(series, s, f, d, e)  # noqa: E731

        def tce_at(e):
            t = BL.tangible_common(line("stockholders_equity", e), line("preferred_stock", e),
                                   line("goodwill", e), line("intangibles", e))
            if cohort == "life":
                a = line("aoci", e)
                return t - a if t is not None and a is not None else None
            return t

        tce = tce_at(end)
        prior_end = next((e for e, _ in sorted(
            _known(series.get((s, "quarterly", "stockholders_equity"), []), d)
            + _known(series.get((s, "annual", "stockholders_equity"), []), d), reverse=True)
            if 330 <= (end - e).days <= 400), None)
        tce_prior = tce_at(prior_end) if prior_end else None
        to_common, ni, pref = (ttm(series, s, f, d) for f in
                               ("net_income_to_common", "net_income", "preferred_dividends"))
        income = to_common if to_common is not None else (
            ni - pref if ni is not None and pref is not None else ni)
        claims, prem = ttm(series, s, "claims_incurred_net", d), ttm(series, s, "premiums_earned_net", d)
        shares = r["mcap"] / r["price"]
        out.append({"symbol": s, "cohort": cohort, "price": r["price"], "market_cap": r["mcap"],
                    "tbvps": tce / shares if tce else None,
                    "rote": BL.rote(income, tce, tce_prior),
                    "loss_ratio": claims / prem if claims and prem and prem > 0 else None})
    return pl.DataFrame(out, schema={"symbol": pl.Utf8, "cohort": pl.Utf8, "price": pl.Float64,
                                     "market_cap": pl.Float64, "tbvps": pl.Float64, "rote": pl.Float64,
                                     "loss_ratio": pl.Float64})


def weekly_volatility(wk_by: dict, s, d) -> float | None:
    """Annualised volatility of the year of weekly closes before d, as
    `fair_value::weekly_volatility` measures it live. None under 40 weeks."""
    g = wk_by.get(s)
    if g is None:
        return None
    weeks, px = g
    i1 = np.searchsorted(weeks, np.datetime64(d), side="right")
    seg = px[max(0, i1 - 53):i1]
    if len(seg) < 40 or (seg <= 0).any():
        return None
    return float(np.std(np.diff(np.log(seg)), ddof=1) * math.sqrt(52))


def gross_profitability(row) -> float | None:
    """Trailing gross profit over total assets for a panel row (Novy-Marx)."""
    ta = row["bal"].get("total_assets")
    gp = row.get("gp")
    if gp is None or ta is None or not ta > 0 or not math.isfinite(gp):
        return None
    return gp / ta


def piotroski_at(series, s, d):
    """The Piotroski F-score as known at d: (signals passed, signals computed).

    Eight of the nine signals: the cache holds no current liabilities, so the
    current-ratio signal is left out and the gate reads the share passed, not
    the count. None when fewer than six could be computed, which the model
    treats as a score it cannot check.
    """
    y = d - timedelta(days=365)
    bal = lambda f, t: latest(series, s, f, t)[0]  # noqa: E731
    ta, ta_p = bal("total_assets", d), bal("total_assets", y)
    ni, ni_p = ttm(series, s, "net_income", d), ttm(series, s, "net_income", y)
    ocf = ttm(series, s, "operating_cash_flow", d)
    rev, rev_p = ttm(series, s, "revenue", d), ttm(series, s, "revenue", y)
    gp, gp_p = ttm(series, s, "gross_profit", d), ttm(series, s, "gross_profit", y)
    ltd, ltd_p = bal("debt_noncurrent", d), bal("debt_noncurrent", y)
    sh, sh_p = latest(series, s, "shares_diluted", d)[0], latest(series, s, "shares_diluted", y)[0]

    def ok(*xs):
        return all(x is not None and math.isfinite(x) for x in xs)

    sig = []
    if ok(ni, ta) and ta > 0:
        sig.append(ni / ta > 0)
    if ok(ocf):
        sig.append(ocf > 0)
    if ok(ni, ta, ni_p, ta_p) and ta > 0 and ta_p > 0:
        sig.append(ni / ta > ni_p / ta_p)
    if ok(ni, ocf):
        sig.append(ocf > ni)
    if ok(ltd, ta, ltd_p, ta_p) and ta > 0 and ta_p > 0:
        sig.append(ltd / ta <= ltd_p / ta_p)
    if ok(sh, sh_p) and sh_p > 0 and sh / sh_p < 1.5:  # a larger jump is a split
        sig.append(sh / sh_p <= 1.02)
    if ok(gp, rev, gp_p, rev_p) and rev > 0 and rev_p > 0:
        sig.append(gp / rev > gp_p / rev_p)
    if ok(rev, ta, rev_p, ta_p) and ta > 0 and ta_p > 0:
        sig.append(rev / ta > rev_p / ta_p)
    return (float(sum(sig)), float(len(sig))) if len(sig) >= 6 else None


# ---------------------------------------------------------------- build

#: FV_BT_GM=quarter values every company on its latest quarter's gross margin
#: instead of the trailing twelve months', for subject and peers alike, as
#: the live model read it until October 2026.
GM_BASIS = os.environ.get("FV_BT_GM", "ttm")


def margin_pct(fraction):
    """A gross margin as the model reads it, in percent. Since 2 December 2026 it
    no longer guesses the unit by size; sent as fractions, every margin read as
    under 1% and was dropped, so the backtests of v28 to v31 ran without the
    margin adjustments the live model makes."""
    return None if fraction is None else fraction * 100


def quarter_margin(series, s, d):
    """The latest filed quarter's gross profit over its revenue, at d."""
    rev = _known(series.get((s, "quarterly", "revenue"), []), d)
    if not rev or (d - rev[0][0]).days > 200 or rev[0][1] <= 0:
        return None
    end, r = rev[0]
    gp = dict(_known(series.get((s, "quarterly", "gross_profit"), []), d)).get(end)
    if gp is None:
        cor = dict(_known(series.get((s, "quarterly", "cost_of_revenue"), []), d)).get(end)
        gp = r - cor if cor is not None else None
    return gp / r if gp is not None else None


#: FV_CONVERTIBLES=1 takes the shares convertible notes add back out of the
#: diluted count, the notes being in net debt (equifolio-api
#: `net_of_convertibles`). On, as production is since 10 December 2026: on
#: 2017-2025 it changed 1,323 of 64,069 inputs and missed the method gate by a
#: hair (date IC 0.0584 against 0.0585, first half lower); shipped on the
#: accounting, by the user's decision. FV_CONVERTIBLES=0 replays the old count.
FV_CONVERTIBLES = os.environ.get("FV_CONVERTIBLES", "1") != "0"


def convertible_share(series, s, d, sh, sh_end):
    """The fraction of the diluted count `sh` (period `sh_end`) that is
    convertible notes as if converted, never past the count's own dilution
    over basic, read off the same period. 0 without a basic count."""
    def same(f):
        v, end = latest(series, s, f, d)
        return v if end == sh_end and v is not None and math.isfinite(v) and v > 0 else None
    conv, basic = same("shares_convertible"), same("shares_basic")
    if not sh or conv is None or basic is None or basic >= sh:
        return 0.0
    return min(conv, sh - basic) / sh


#: What the company owes. `total`, as equifolio-api's `financials::total_debt`:
#: the filed total where it is larger than the two lines and as recent. `lines`
#: is what the live model read through v28, blind to a debt filed only as a
#: total (RH: $14M on the line, $2.38bn in the note). `empty` is the total only
#: where both lines are nothing, which this script assumed until then.
FV_DEBT = os.environ.get("FV_DEBT", "total")


def debt_at(lines: list[tuple], total: tuple, mode: str = "total") -> float:
    """Debt from the (value, period end) of each line and of the total."""
    on_lines = sum(v or 0 for v, _ in lines)
    value, end = total
    if mode == "lines" or not value:
        return on_lines
    if mode == "empty":
        return on_lines or value
    lines_end = max((e for v, e in lines if v is not None), default=None)
    return max(on_lines, value) if lines_end is None or end >= lines_end else on_lines


def fundamentals_at(series, s, d):
    rev = ttm(series, s, "revenue", d)
    ni = ttm(series, s, "net_income", d)
    ocf = ttm(series, s, "operating_cash_flow", d)
    capex = ttm(series, s, "capex", d)
    oi = ttm(series, s, "operating_income", d)
    da = ttm(series, s, "depreciation_amortization", d)
    clc = ttm(series, s, "contract_liability_change", d)
    gp = ttm(series, s, "gross_profit", d)
    if gp is None:
        cor = ttm(series, s, "cost_of_revenue", d)
        gp = rev - cor if (rev is not None and cor is not None) else None
    sh, sh_end = latest(series, s, "shares_diluted", d)
    conv_share = convertible_share(series, s, d, sh, sh_end)
    dated = {f: latest(series, s, f, d) for f in BAL}
    bal = {f: v for f, (v, _) in dated.items()}
    debt = debt_at([dated["debt_current"], dated["debt_noncurrent"]], dated["debt_total"], FV_DEBT)
    net_debt = debt - (bal["cash_and_equivalents"] or 0) - (bal["short_term_investments"] or 0)
    ebitda = (oi + (da or 0)) if oi is not None else None
    rev_prior = ttm_prior(series, s, "revenue", d)
    growth = (rev / rev_prior - 1) if (rev and rev_prior and rev_prior > 0) else None
    return dict(rev=rev, ni=ni, ocf=ocf, capex=abs(capex) if capex is not None else None,
                ebitda=ebitda, oi=oi, gp=gp, shares=sh, shares_end=sh_end, conv_share=conv_share,
                bal=bal, debt=debt,
                net_debt=net_debt, growth=growth, clc=clc)


def build(out_dir: str):
    os.makedirs(out_dir, exist_ok=True)
    ch = _client()
    rates = load_rates(ch)
    ads_listed = ({x for (x,) in ch.query("SELECT symbol FROM adr_ratios FINAL WHERE ratio != 1").result_rows}
                  if FV_BOOK_LENS else set())
    # History starts where the fails-to-deliver file did; scoring starts a
    # year later so the own-history arm has something to look back on.
    # FV_BT_START moves it earlier now that file is backfilled to 2004. The
    # floor is the filings, not the prices: XBRL was phased in over 2009-11,
    # so a start before 2010 adds dates with almost no fundamentals.
    start = date.fromisoformat(os.environ.get("FV_BT_START", "2017-09-01"))
    grid = quarter_ends(start, date.today() - timedelta(days=HORIZON + 30))
    resell = FV_PRICES == "resellable"
    cache = os.path.join(out_dir, "load_resellable.pkl" if resell else "load.pkl")
    import pickle
    if os.path.exists(cache):
        with open(cache, "rb") as fh:
            series, sic, syms, px, wk, ftd, monthly, rets = pickle.load(fh)
    else:
        series, sic, syms, px, wk, ftd = load(ch, grid, prices=not resell)
        monthly = rets = None
        if resell:
            monthly, rets = load_resellable(ch, grid[0] - timedelta(days=760), series)
        with open(cache, "wb") as fh:
            pickle.dump((series, sic, syms, px, wk, ftd, monthly, rets), fh)
    if resell:
        from src.transform.ratings import prices as P
        mon_idx, ret_idx = index_monthly(monthly), index_returns(rets)
    else:
        px = px.sort_values(["symbol", "dt"])
        px_by_sym = {s: (list(g.dt), list(g.close), list(g.adj_close)) for s, g in px.groupby("symbol")}

    # Pass 1: a market panel per date — size, multiples, price — for every
    # symbol with a usable price basis.
    panel: dict[date, dict[str, dict]] = {}
    factors: dict[date, dict[str, float]] = {}
    for d in grid:
        fac = {} if resell else split_factors(px, ftd, d)
        factors[d] = fac
        rows = {}
        ts = pd.Timestamp(d)
        for s in syms:
            if resell:
                # As traded, beside an as-reported share count: a split after
                # the count's period end rescales the count.
                ep = entry_price(mon_idx, s, d)
                if ep is None:
                    continue
                fu = fundamentals_at(series, s, d)
                if not fu["shares"] or fu["shares"] <= 0:
                    continue
                shares = fu["shares"] * splits_between(ret_idx, s, fu["shares_end"], d)
                price = adj_px = ep[0]
            else:
                f = fac.get(s)
                lc = last_close(px_by_sym, s, ts)
                if f is None or lc is None:
                    continue
                fu = fundamentals_at(series, s, d)
                if not fu["shares"] or fu["shares"] <= 0:
                    continue
                # The share count is on the basis of the day its period ended. A
                # split between then and now is in the ratio of the two factors.
                f_then = _factor_near(factors, fu["shares_end"], s)
                shares = fu["shares"] * (f_then / f if f_then else 1.0)
                price, adj_px = lc[0] * f, lc[1]
            mcap = price * shares
            rows[s] = dict(fu, price=price, adj_px=adj_px, shares=shares, mcap=mcap,
                           pe=mcap / fu["ni"] if fu["ni"] and fu["ni"] > 0 else None,
                           ps=mcap / fu["rev"] if fu["rev"] and fu["rev"] > 0 else None,
                           ev_ebitda=(mcap + fu["net_debt"]) / fu["ebitda"] if fu["ebitda"] and fu["ebitda"] > 0 else None,
                           ev_sales=(mcap + fu["net_debt"]) / fu["rev"] if fu["rev"] and fu["rev"] > 0 else None,
                           pfcf=mcap / (fu["ocf"] - fu["capex"]) if (fu["ocf"] is not None and fu["capex"] is not None and fu["ocf"] - fu["capex"] > 0) else None,
                           gm=(quarter_margin(series, s, d) if GM_BASIS == "quarter" else
                               fu["gp"] / fu["rev"] if fu["gp"] is not None and fu["rev"] and fu["rev"] > 0 else None))
        panel[d] = rows
        print(f"{d}: {len(rows):,} priced, {sum(1 for v in fac.values() if v != 1.0)} split-adjusted",
              file=sys.stderr)

    # Pass 2: model inputs, one JSON line per (date, symbol) in the universe.
    # With FV_BT_GUIDANCE=1 a second input set is written beside the first, in
    # <out_dir>_guided: identical except that where a company had filed an
    # outlook by the date, its guided growth replaces the trailing growth, as
    # the live model does. The two runs then differ only in that.
    guided_dir = out_dir.rstrip("/") + "_guided"
    guidance = load_guidance(ch) if os.environ.get("FV_BT_GUIDANCE") == "1" else None
    if guidance is not None:
        os.makedirs(guided_dir, exist_ok=True)
    gh = open(os.path.join(guided_dir, "inputs.jsonl"), "w") if guidance is not None else None
    n = n_guided = 0
    if not resell:
        wk_sorted = wk.sort_values(["symbol", "wk"])
        wk_by = {s: (g.wk.values, g.px.values) for s, g in wk_sorted.groupby("symbol")}
    guid = load_guidance(ch) if FV_FORWARD == "forecast" else None
    if FV_BT_PEERS == "named":
        NAMED.update(load_named(ch))
        print(f"named competitors for {len(NAMED):,} companies", file=sys.stderr)
    if FV_BT_IPO:
        load_ipo(ch)
    from src.transform import revenue_forecast as RF
    with open(os.path.join(out_dir, "inputs.jsonl"), "w") as fh, \
         open(os.path.join(out_dir, "universe.jsonl"), "w") as uh:
        for gi, d in enumerate(grid):
            if gi < 4:
                continue  # a year of history first
            rows = panel[d]
            beta = {} if resell else betas(wk, d)
            if resell:
                vol_d = dict(P.price_features(rets, d).select("symbol", "sigma_1y").iter_rows())
            if FV_FORWARD == "forecast":
                bands = RF.industry_bands({x: r["growth"] for x, r in rows.items() if r["growth"] is not None},
                                          {x: sic[x][:2] for x in rows})

                def fwd_of(x, d=d, rows=rows, bands=bands):
                    rr = rows.get(x)
                    if rr is None:
                        return None
                    gd = guidance_at(series, guid, x, d) if guid and FV_FORECAST_GUIDANCE == "1" else None
                    if gd:
                        return max(-0.5, min(1.0, gd["implied_growth"] / 100))
                    med, lo, hi = bands.get(sic[x][:2], bands[""])
                    return RF.forecast_growth(rr["growth"], med, lo, hi)
            uni = {s: r for s, r in rows.items() if r["mcap"] >= MIN_MCAP and r["price"] >= MIN_PRICE}
            lens_d = {}
            if FV_BOOK_LENS:
                from src.transform import book_lens as BL
                panel_d = lens_rows(series, sic, d, rows, skip=ads_listed)
                fitted = BL.fit(panel_d).join(panel_d, on="symbol")
                lens_d = {x["symbol"]: x for x in fitted.iter_rows(named=True)}
            by_sic: dict[str, list] = defaultdict(list)
            for s, r in rows.items():
                if r["mcap"] >= 100e6:
                    by_sic[sic[s]].append(s)
            for s, r in uni.items():
                inp = inputs_for(series, s, d, r, rows, by_sic, sic, beta, panel, grid[:gi])
                if inp is None:
                    continue
                inp["volatility_1y"] = vol_d.get(s) if resell else weekly_volatility(wk_by, s, d)
                if FV_FORWARD == "forecast":
                    inp = with_forward(inp, "forecast", own=fwd_of(s),
                                       peers=[fwd_of(p) for p in peers_for(s, r, rows, by_sic, sic)])
                elif FV_FORWARD == "off":
                    inp = with_forward(inp, "off", own=None, peers=[])
                if s in lens_d:
                    lx = lens_d[s]
                    inp["book_lens"] = {"cohort": lx["cohort"], "justified_ptb": lx["justified_ptb"],
                                        "tbvps_common": lx["tbvps"], "resid_sd": lx["book_lens_resid_sd"]}
                if FV_FORECAST_GUIDANCE == "divergent" and guid:
                    gd = guidance_at(series, guid, s, d)
                    if gd:
                        inp["guidance"] = gd
                inp.update(rates_at(rates, d))
                gap_pts = guide_gap(inp)
                key = f"{d}|{s}"
                fh.write(json.dumps({"key": key, "inputs": inp}) + "\n")
                guided = guidance_at(series, guidance, s, d) if guidance is not None else None
                if gh is not None:
                    if guided:
                        n_guided += 1
                        inp = dict(inp, guidance=guided, forward_revenue_growth=max(
                            -0.5, min(1.0, guided["implied_growth"] / 100)))
                    gh.write(json.dumps({"key": key, "inputs": inp}) + "\n")
                uh.write(json.dumps({"key": key, "date": str(d), "symbol": s, "sic": sic[s],
                                     "guided": bool(guided), "guide_gap": gap_pts,
                                     "mcap": r["mcap"], "price": r["price"], "adj_px": r["adj_px"], "pe": r["pe"],
                                     "ps": r["ps"], "pfcf": r["pfcf"], "ev_ebitda": r["ev_ebitda"]}) + "\n")
                n += 1
    if gh is not None:
        gh.close()
        import shutil
        shutil.copy(os.path.join(out_dir, "universe.jsonl"), os.path.join(guided_dir, "universe.jsonl"))
    print(f"wrote {n:,} model inputs, {n_guided:,} with guidance", file=sys.stderr)


def _factor_near(factors: dict, when, sym: str):
    """Split factor at the grid date nearest a period end, if one is known."""
    if when is None or not factors:
        return None
    best = min(factors, key=lambda g: abs((g - when).days))
    if abs((best - when).days) > 60:
        return None
    return factors[best].get(sym)


#: FV_BT_PEERS=named puts the competitors each company's 10-K names first, as
#: /v1/peers does (src/transform/named_competitors.py), within SIZE_RATIO of
#: its size; the SIC ranking fills the rest. The lists are read from the
#: newest 10-Ks, so earlier dates see a later list: rivals change slowly, but
#: it is a lookahead, and a gain has to clear it.
FV_BT_PEERS = os.environ.get("FV_BT_PEERS", "sic")
NAMED: dict[str, list[str]] = {}

#: With FV_BT_IPO=1: each listing's IPO date, its segment figures (with the
#: date each was filed) and each segment's peers, as the app's
#: `ipo_valuation` reads them from /v1/segments.
LISTED: dict[str, date] = {}
SEGMENT_FIGURES: dict[str, list[tuple]] = defaultdict(list)
SEGMENT_PEERS: dict[tuple[str, str], list[str]] = defaultdict(list)


def load_ipo(ch) -> None:  # pragma: no cover - db
    for sym, ipo in ch.query("SELECT symbol, argMax(ipo_date, as_of) FROM listings GROUP BY symbol").result_rows:
        LISTED[sym] = ipo
    for sym, *row in ch.query(
            "SELECT symbol, segment, field, period_end, months, argMax(value, filed), min(filed) "
            "FROM segment_financials FINAL GROUP BY symbol, segment, field, period_end, months").result_rows:
        SEGMENT_FIGURES[sym].append(tuple(row))
    for sym, seg, peer in ch.query("SELECT symbol, segment, peer FROM segment_peers FINAL "
                                   "ORDER BY similarity DESC").result_rows:
        SEGMENT_PEERS[(sym, seg)].append(peer)
    print(f"listings: {len(LISTED):,}, with segments: {len(SEGMENT_FIGURES):,}", file=sys.stderr)


def ipo_at(s, d: date, rows) -> dict | None:
    """The `ipo` input for a company listed less than a year before `d` that
    had filed two or more segments by then; its segment peers as priced in the
    panel at `d`."""
    from src.transform.listings import newly_listed
    from src.transform.segment_financials import summary

    if not newly_listed(LISTED.get(s), d):
        return None
    segs = summary(SEGMENT_FIGURES.get(s, []), as_of=d)
    if len(segs) < 2:
        return None
    out = []
    for x in segs:
        peers = [p for p in SEGMENT_PEERS.get((s, x["segment"]), []) if p in rows and p != s]
        out.append({
            "name": x["segment"], "revenue_share": x["revenue_share"] or 0.0,
            "revenue_growth": x["revenue_growth"],
            "gross_margin": margin_pct(x["gross_margin"]),
            "operating_margin": x["operating_margin"],
            "peers": [{"gross_margin": margin_pct(rows[p]["gm"]), "ev_sales": rows[p]["ev_sales"], "forward_pe": None,
                       "revenue_growth": rows[p]["growth"]} for p in peers],
            "peer_symbols": peers,
        })
    return {"ipo_date": LISTED[s].isoformat(), "segments": out}


def load_named(ch) -> dict[str, list[str]]:  # pragma: no cover - db
    """{symbol: [named competitor symbols, most named first]}, one ticker per issuer."""
    tick = dict(ch.query(
        "SELECT cik, argMax(symbol, mcap) FROM (SELECT p.cik AS cik, p.symbol AS symbol, "
        "argMax(m.value, m.dt) AS mcap FROM company_profiles AS p FINAL INNER JOIN metric_values AS m "
        "ON m.symbol = p.symbol AND m.metric = 'market_cap' WHERE p.cik > 0 "
        "GROUP BY p.cik, p.symbol) GROUP BY cik").result_rows)
    out: dict[str, list[str]] = defaultdict(list)
    for cik, other, _ in ch.query(
            "SELECT cik, competitor_cik, mentions FROM named_competitors FINAL "
            "WHERE computed_at = (SELECT max(computed_at) FROM named_competitors) "
            "ORDER BY cik, mentions DESC").result_rows:
        if cik in tick and other in tick:
            out[tick[cik]].append(tick[other])
    return dict(out)


def peers_for(s, r, rows, by_sic, sic):
    if FV_BT_PEERS == "named" and NAMED.get(s):
        from src.transform.business_peers import SIZE_RATIO
        named = [p for p in NAMED[s] if p in rows and rows[p]["mcap"] > 0
                 and max(rows[p]["mcap"], r["mcap"]) / min(rows[p]["mcap"], r["mcap"]) <= SIZE_RATIO]
        if named:
            rest = [p for p in _sic_peers(s, r, rows, by_sic, sic) if p not in named]
            return (named + rest)[:N_PEERS]
    return _sic_peers(s, r, rows, by_sic, sic)


def _sic_peers(s, r, rows, by_sic, sic):
    code = sic[s]
    for width in (4, 3, 2):
        pool = [p for c, ss in by_sic.items() if c[:width] == code[:width] for p in ss if p != s]
        if len(pool) >= 3:
            pool.sort(key=lambda p: abs(math.log(rows[p]["mcap"] / r["mcap"])))
            return pool[:N_PEERS]
    return []


def inputs_for(series, s, d, r, rows, by_sic, sic, beta, panel, prior_grid):
    if r["rev"] is None and r["ni"] is None:
        return None
    # The market value stays on the full count; the model's count is net of
    # the convertible notes it carries in net debt.
    shares = r["shares"] * (1 - r.get("conv_share", 0.0)) if FV_CONVERTIBLES else r["shares"]
    ttm_fcf = (r["ocf"] - r["capex"]) if (r["ocf"] is not None and r["capex"] is not None) else None

    ocf_a = dict(annual(series, s, "operating_cash_flow", d))
    capex_a = dict(annual(series, s, "capex", d))
    rev_a = annual(series, s, "revenue", d)
    fcf_hist = [ocf_a[e] - abs(capex_a[e]) for e in sorted(ocf_a, reverse=True) if e in capex_a]
    rev_hist = [v for _, v in rev_a]
    capex_hist = [abs(capex_a[e]) for e, _ in rev_a if e in capex_a]

    # Own history: the multiples this company carried at each of the last five
    # year-ends in the panel.
    hist = defaultdict(list)
    for back in range(4, 21, 4):
        if len(prior_grid) < back:
            break
        past = panel[prior_grid[-back]].get(s)
        if not past:
            continue
        for k in ("pe", "ps", "ev_ebitda", "pfcf"):
            if past[k] and past[k] > 0:
                hist[k].append(past[k])

    peers = peers_for(s, r, rows, by_sic, sic)
    pr = [rows[p] for p in peers]

    sbc = ttm(series, s, "sbc", d)
    if sbc is None:
        a = annual(series, s, "sbc", d, 1)
        sbc = a[0][1] if a else None
    interest = ttm(series, s, "interest_expense", d)
    if interest is None:
        a = annual(series, s, "interest_expense", d, 1)
        interest = a[0][1] if a else None
    tax = effective_tax(ttm(series, s, "income_tax_expense", d), ttm(series, s, "pretax_income", d))

    ttm_eps = r["ni"] / shares if r["ni"] is not None else None
    ttm_ocf = r["ocf"]
    if ONE_OFF:
        o = one_off(series, s, d, r["rev"], tax)
        if o:
            after_tax, cash = o
            if r["ni"] is not None:
                ttm_eps = (r["ni"] - after_tax) / shares
            ttm_fcf = ttm_fcf - cash if ttm_fcf is not None else None
            ttm_ocf = ttm_ocf - cash if ttm_ocf is not None else None

    b = r["bal"]

    def pos(k):
        v = b.get(k)
        return v if v is not None and math.isfinite(v) and v > 0 else None

    # Mirrors `OtherClaims::from_facts`: the DCF's claims beyond net debt.
    claim_parts = [pos(k) for k in ("minority_interest", "preferred_stock", "pension_liability",
                                     "long_term_investments", "equity_method_investments")]
    other_claims = None if all(v is None for v in claim_parts) else {
        "minority_interest": claim_parts[0] or 0.0,
        "preferred_stock": claim_parts[1] or 0.0,
        "pension_deficit": (claim_parts[2] or 0.0) * (1 - min(max(tax, 0.0), 0.35)),
        "investments": (claim_parts[3] or 0.0) + (claim_parts[4] or 0.0),
    }
    # Mirrors `fair_value::apply_quality_gate`. The gate changes only the
    # verdict, and the model reports when it held one back (`quality_hold` in
    # the outputs), so one run scores both with and without it.
    f_score = piotroski_at(series, s, d)
    return {
        # Absent unless FV_BT_IPO, so the default run's inputs are unchanged.
        **({"ipo": ipo_at(s, d, rows)} if FV_BT_IPO else {}),
        "quality": {"passed": f_score[0], "of": f_score[1]} if f_score else None,
        "other_claims": other_claims,
        # Mirrors `fair_value::apply_profitability_gate`: gross profit over
        # total assets, the company's and its peers'.
        "gross_profitability": gross_profitability(r),
        "peer_gross_profitability": [
            g for g in (gross_profitability(p) for p in pr) if g is not None],
        "current_price": r["price"],
        "shares_diluted": shares,
        "ttm_fcf": ttm_fcf,
        "ttm_operating_cf": ttm_ocf,
        "ttm_contract_liability_change": r.get("clc"),
        "ttm_capex": r["capex"],
        "ttm_revenue": r["rev"],
        "ttm_ebitda": r["ebitda"],
        "ttm_operating_income": r.get("oi"),
        "ttm_eps": ttm_eps,
        "fcf_history": fcf_hist,
        "revenue_history": rev_hist,
        "capex_history": capex_hist,
        "net_debt": r["net_debt"],
        "beta": beta.get(s),
        "hist_pe": hist["pe"],
        "hist_ps": hist["ps"],
        "hist_ev_ebitda": hist["ev_ebitda"],
        "hist_pfcf": hist["pfcf"],
        "sector": None,
        "sic": sic[s],
        "asset_type": "Stock",
        "peer_pe": [p["pe"] for p in pr if p["pe"] and p["pe"] > 0],
        "peer_ev_ebitda": [p["ev_ebitda"] for p in pr if p["ev_ebitda"] and p["ev_ebitda"] > 0],
        "peer_ps": [p["ps"] for p in pr if p["ps"] and p["ps"] > 0],
        "forward_eps": None,
        "forward_revenue_growth": r["growth"],
        "peer_forward": [{"gross_margin": margin_pct(p["gm"]), "ev_sales": p["ev_sales"], "forward_pe": None,
                          "revenue_growth": p["growth"]} for p in pr],
        "gross_margin": margin_pct(r["gm"]),
        "balance_sheet": {
            "shares_diluted": shares, "market_cap": r["mcap"],
            "stockholders_equity": b["stockholders_equity"], "goodwill": b["goodwill"],
            "intangibles": b["intangibles"], "total_assets": b["total_assets"],
            "total_liabilities": b["total_liabilities"], "current_assets": b["current_assets"],
            "cash_and_equivalents": b["cash_and_equivalents"],
            "short_term_investments": b["short_term_investments"],
            "receivables": b["receivables"], "inventory": b["inventory"],
        },
        "capital": {"ttm_sbc": abs(sbc) if sbc is not None else None,
                    "ttm_interest": abs(interest) if interest is not None else None,
                    "tax_rate": tax, "total_debt": r["debt"] if r["debt"] > 0 else None},
    }


# ---------------------------------------------------------------- run

def run(out_dir: str, binary: str):
    with open(os.path.join(out_dir, "inputs.jsonl"), "rb") as i, \
         open(os.path.join(out_dir, "outputs.jsonl"), "wb") as o:
        subprocess.run([binary, "fv-batch"], stdin=i, stdout=o, check=True)


# ---------------------------------------------------------------- score

def _spearman(a: pd.Series, b: pd.Series) -> float:
    return a.rank().corr(b.rank())


def _date_ic(df):
    f = df.dropna(subset=["upside"])
    per = f.groupby("date").apply(lambda g: _spearman(g.upside, g.y) if len(g) >= 30 else np.nan,
                                  include_groups=False).dropna()
    return float(per.mean()) if len(per) else None


def _pooled_ic(df):
    f = df.dropna(subset=["upside"])
    return float(_spearman(f.upside, f.y)) if len(f) >= 30 else None


def _spreads(df):
    m = df.groupby(["date", "verdict"]).y.mean().unstack().mean()
    get = lambda k: float(m[k]) if k in m and pd.notna(m[k]) else None  # noqa: E731
    u, f, e = get("undervalued"), get("fair"), get("expensive")
    return {"under_minus_fair": None if u is None or f is None else u - f,
            "fair_minus_expensive": None if f is None or e is None else f - e}


def _abs_log_error(df):
    f = df[(df.fair_value > 0) & (df.ret > -1)].dropna(subset=["fair_value", "ret"])
    return float(np.median(np.abs(np.log(f.price * (1 + f.ret) / f.fair_value)))) if len(f) else None


def gate_report(base, cand, gap: float) -> dict:
    """Spec §3's gate: blend ships when the overall IC holds, the divergent
    rows' IC rises and the verdict spreads keep their signs; else withhold
    ships when the divergent rows are where the baseline errs most; else
    nothing does. The divergent rows are chosen once, from the candidate's
    guide_gap, and the same keys are taken from both frames."""
    hint = ("the baseline must be built with FV_FORECAST_GUIDANCE=divergent "
            "and run with FV_X_GUIDE_MODE=0")
    if "guide_gap" not in base.columns or "key" not in base.columns:
        raise ValueError(f"baseline lacks key/guide_gap: {hint}")
    both = base[["key", "guide_gap"]].merge(cand[["key", "guide_gap"]], on="key", suffixes=("_b", "_c"))
    same = (both.guide_gap_b == both.guide_gap_c) | (both.guide_gap_b.isna() & both.guide_gap_c.isna())
    if not same.all():
        raise ValueError(f"baseline and candidate guide_gap disagree on {int((~same).sum())} keys: {hint}")
    div_keys = set(cand.loc[cand.guide_gap > gap, "key"])
    if not div_keys:
        raise ValueError(f"no divergent rows at gap {gap}: nothing to gate")
    div = lambda df: df[df.key.isin(div_keys)]  # noqa: E731
    rest = lambda df: df[~df.key.isin(div_keys)]  # noqa: E731
    rep = {"gap": gap, "divergent_rows": int(len(div(base))), "divergent_ic_basis": "pooled",
           "ic_base": _date_ic(base), "ic_cand": _date_ic(cand),
           "div_ic_base": _pooled_ic(div(base)), "div_ic_cand": _pooled_ic(div(cand)),
           "spreads_base": _spreads(base), "spreads_cand": _spreads(cand),
           "abs_log_err_div": _abs_log_error(div(base)),
           "abs_log_err_rest": _abs_log_error(rest(base))}
    signs = all(a is not None and b is not None and np.sign(a) == np.sign(b)
                for a, b in ((rep["spreads_base"][k], rep["spreads_cand"][k])
                             for k in ("under_minus_fair", "fair_minus_expensive")))
    nums = [rep[k] for k in ("ic_base", "ic_cand", "div_ic_base", "div_ic_cand")]
    blend = all(v is not None for v in nums) and rep["ic_cand"] >= rep["ic_base"] \
        and rep["div_ic_cand"] > rep["div_ic_base"] and signs
    e_div, e_rest = rep["abs_log_err_div"], rep["abs_log_err_rest"]
    withhold = e_div is not None and e_rest is not None and e_div > e_rest
    rep["ships"] = "blend" if blend else "withhold" if withhold else "none"
    return rep


def gate(base_dir: str, cand_dir: str, gap: str):
    """Both dirs must have been scored (`score` writes scored.parquet)."""
    rep = gate_report(pd.read_parquet(os.path.join(base_dir, "scored.parquet")),
                      pd.read_parquet(os.path.join(cand_dir, "scored.parquet")), float(gap))
    print(json.dumps(rep, indent=1, default=str))


# ---------------------------------------------------------------- rate-linked DCF (§6.2)

#: A rate older than this before the quarter end is not that day's rate (as /v1/macro/rates).
RATE_STALE_DAYS = 7


def load_rates(ch) -> dict[str, list[tuple]]:  # pragma: no cover - db
    """The 10-year nominal and real Treasury par yields (percent), oldest first. Daily
    Treasury values are final on the day, so the latest vintage is the one known then."""
    rows = ch.query("SELECT series_id, period, argMax(value, vintage) FROM macro_observations FINAL "
                    "WHERE series_id IN ('ust_par_10y', 'ust_real_10y') GROUP BY series_id, period "
                    "ORDER BY series_id, period").result_rows
    out: dict[str, list[tuple]] = {"ust_par_10y": [], "ust_real_10y": []}
    for sid, period, value in rows:
        out[sid].append((period, float(value)))
    return out


def rates_at(rates: dict[str, list[tuple]], d) -> dict:
    """{"rf_10y", "breakeven_10y"} as fractions on `d`: the last value on or before it, none
    older than RATE_STALE_DAYS; the breakeven on the latest date both legs share."""
    lo = d - timedelta(days=RATE_STALE_DAYS)
    nom = {p: v for p, v in rates.get("ust_par_10y", []) if lo <= p <= d}
    real = {p: v for p, v in rates.get("ust_real_10y", []) if lo <= p <= d}
    both = sorted(set(nom) & set(real))
    return {"rf_10y": nom[max(nom)] / 100 if nom else None,
            "breakeven_10y": (nom[both[-1]] - real[both[-1]]) / 100 if both else None}


#: Spec §6.2's calendar years for the calibration measure.
CAL_YEARS = range(2018, 2026)


def yearly_calibration(df) -> dict[int, float]:
    """Median DCF / price per calendar year of the quarter-end dates, over rows with a DCF,
    for the spec's years (CAL_YEARS) only."""
    f = df[(df.dcf > 0) & (df.price > 0) & pd.to_datetime(df.date).dt.year.isin(list(CAL_YEARS))]
    return {int(y): float(g) for y, g in (f.dcf / f.price).groupby(pd.to_datetime(f.date).dt.year).median().items()}


def calibration_error(yearly: dict[int, float]) -> float:
    return float(np.mean([abs(m - 1) for m in yearly.values()]))


def rate_gate_report(base, cand, tr_base: dict, tr_cand: dict) -> dict:
    """Spec §6.2's gate for one candidate against the flat 8% (A): the premium fit holds
    (median DCF / price within 0.03 of 1), ranking holds (date IC no more than 0.002
    lower), calibration through rate moves improves (lower mean distance of the yearly
    medians from 1), and each verdict's three-year outcome is within a point of A's with
    the order undervalued > fair > expensive kept."""
    f = cand[(cand.dcf > 0) & (cand.price > 0)]
    fit = float((f.dcf / f.price).median())
    yb, yc = yearly_calibration(base), yearly_calibration(cand)
    ib, ic = _date_ic(base), _date_ic(cand)
    groups = ("undervalued", "fair", "expensive")
    track_ok = all(g in tr_base and g in tr_cand and abs(tr_cand[g] - tr_base[g]) <= 0.01 for g in groups) \
        and tr_cand.get("undervalued", 0) > tr_cand.get("fair", 0) > tr_cand.get("expensive", 0)
    rep = {"fit_median": fit, "fit_ok": abs(fit - 1) <= 0.03,
           "ic_base": ib, "ic_cand": ic, "ic_ok": ib is not None and ic is not None and ic >= ib - 0.002,
           "yearly_base": yb, "yearly_cand": yc,
           "cal_err_base": calibration_error(yb), "cal_err_cand": calibration_error(yc),
           "track_base": tr_base, "track_cand": tr_cand, "track_ok": bool(track_ok)}
    rep["cal_ok"] = rep["cal_err_cand"] < rep["cal_err_base"]
    rep["passes"] = all(rep[k] for k in ("fit_ok", "ic_ok", "cal_ok", "track_ok"))
    return rep


def rate_gate(base_dir: str, cand_dir: str):
    """Both dirs scored (`score`); prints the §6.2 report."""
    rep = rate_gate_report(pd.read_parquet(os.path.join(base_dir, "scored.parquet")),
                           pd.read_parquet(os.path.join(cand_dir, "scored.parquet")),
                           track_record_rel(base_dir), track_record_rel(cand_dir))
    print(json.dumps(rep, indent=1, default=str))


# ---------------------------------------------------------------- method gate (Phase 3)

#: `method-gate` stops before these dates; `final-exam` reads them. Their three-year outcomes
#: had not closed when the records were last measured.
HOLDOUT_FROM = pd.Timestamp("2024-01-01")
EXAMS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "docs", "fv_final_exams.jsonl")
#: The ranking a candidate may lose and still be called no worse: an eighth of
#: the model's own IC (0.039).
IC_MARGIN = 0.005
#: A year's outcome is shared by this many neighbouring quarter ends.
IC_LAGS = 3


def split_holdout(df):
    """(the dates a gate may read, the dates kept back)."""
    held = df.date >= HOLDOUT_FROM
    return df[~held], df[held]


def _ic_by_date(df) -> pd.Series:
    f = df.dropna(subset=["upside"])
    return pd.Series({d: _spearman(g.upside, g.y) for d, g in f.groupby("date") if len(g) >= 30},
                     dtype=float).dropna()


def _overlap_se(x: pd.Series, lags: int) -> float | None:
    """Standard error of a mean over quarter ends whose outcomes overlap for
    `lags` more (Newey-West)."""
    n = len(x)
    if n < 2 * lags + 2:
        return None
    d = x.to_numpy() - x.mean()
    var = d @ d / n + sum(2 * (1 - k / (lags + 1)) * (d[k:] @ d[:-k]) / n for k in range(1, lags + 1))
    return math.sqrt(max(var, 0.0) / (n - 1))


def ic_difference(base: pd.Series, cand: pd.Series) -> dict:
    """The candidate's IC less the base's, date by date, against its own noise.

    The standard error allows for outcomes that overlap (Newey-West). better:
    two standard errors above zero. no worse: the 95% one-sided bound is inside
    IC_MARGIN. worse: two standard errors below zero, and not that small.
    unclear: the sample cannot tell."""
    d = (cand - base).dropna()
    n, se = len(d), _overlap_se(d, IC_LAGS)
    if se is None:
        return {"diff": float(d.mean()) if n else None, "se": None, "t": None, "dates": n, "call": "unclear"}
    diff = float(d.mean())
    t = diff / se if se > 0 else 0.0 if diff == 0 else math.copysign(math.inf, diff)
    call = ("better" if t >= 2 else "no worse" if diff - 1.645 * se > -IC_MARGIN
            else "worse" if t <= -2 else "unclear")
    return {"diff": diff, "se": se, "t": t, "dates": n, "call": call}


def _far_off(df):
    """Share of fair values more than double, or less than half, the price."""
    f = df[(df.fair_value > 0) & (df.price > 0)]
    r = f.fair_value / f.price
    return float(((r > 2) | (r < 0.5)).mean()) if len(f) else None


def record_exam(path: str, name: str, result: dict) -> None:
    """Append a final exam; a candidate sits it once."""
    if os.path.exists(path):
        with open(path) as fh:
            if any(json.loads(x)["name"] == name for x in fh if x.strip()):
                raise ValueError(f"{name} has already sat the final exam: {path}")
    with open(path, "a") as fh:
        fh.write(json.dumps({"name": name, "on": str(date.today()), **result}) + "\n")


def final_exam(base_dir: str, cand_dir: str, name: str):
    if os.path.exists(EXAMS) and any(json.loads(x)["name"] == name for x in open(EXAMS) if x.strip()):
        raise ValueError(f"{name} has already sat the final exam: {EXAMS}")
    _, b = split_holdout(pd.read_parquet(os.path.join(base_dir, "scored.parquet")))
    _, c = split_holdout(pd.read_parquet(os.path.join(cand_dir, "scored.parquet")))
    rep = {"ic_base": _date_ic(b), "ic_cand": _date_ic(c), **ic_difference(_ic_by_date(b), _ic_by_date(c))}
    record_exam(EXAMS, name, rep)
    print(json.dumps(rep, indent=1))


def date_halves(df):
    """The rows of the earlier and the later half of the distinct dates."""
    dates = sorted(df.date.unique())
    cut = dates[len(dates) // 2]
    return df[df.date < cut], df[df.date >= cut]


def _median_ratio(df, col):
    if col not in df.columns:
        return None
    f = df[(df[col] > 0) & (df.price > 0)]
    return float((f[col] / f.price).median()) if len(f) else None


def method_gate_report(base, cand, tr_base: dict, tr_cand: dict) -> dict:
    """A change to how the fair value is computed ships when it ranks stocks better by
    more than luck (`ic_difference`), or ranks them no worse and leaves at least a
    point fewer values far from the price. Either way it may not be worse in either
    half of the dates (a gain in one era only is a fitted accident), the median fair
    value stays as close to the price as before (within 0.03), and each verdict's
    three-year outcome keeps the order undervalued > fair > expensive.

    Until 2026-12-25 any rise in IC passed and any fall failed, however small."""
    base, cand = split_holdout(base)[0], split_holdout(cand)[0]
    (b1, b2), (c1, c2) = date_halves(base), date_halves(cand)
    d = ic_difference(_ic_by_date(base), _ic_by_date(cand))
    halves = [ic_difference(_ic_by_date(b), _ic_by_date(c)) for b, c in ((b1, c1), (b2, c2))]
    rep = {"ic_base": _date_ic(base), "ic_cand": _date_ic(cand),
           "ic_diff": d["diff"], "ic_se": d["se"], "ic_t": d["t"], "ic_call": d["call"],
           "halves_base": [_date_ic(b1), _date_ic(b2)], "halves_cand": [_date_ic(c1), _date_ic(c2)],
           "halves_call": [h["call"] for h in halves],
           "far_off_base": _far_off(base), "far_off_cand": _far_off(cand),
           "dcf_fit_base": _median_ratio(base, "dcf"), "dcf_fit_cand": _median_ratio(cand, "dcf"),
           "fit_base": _median_ratio(base, "fair_value"), "fit_cand": _median_ratio(cand, "fair_value"),
           "spreads_base": _spreads(base) if "verdict" in base.columns else None,
           "spreads_cand": _spreads(cand) if "verdict" in cand.columns else None,
           "track_base": tr_base, "track_cand": tr_cand}
    fo_b, fo_c = rep["far_off_base"], rep["far_off_cand"]
    nearer = fo_b is not None and fo_c is not None and fo_c <= fo_b - 0.01
    rep["ic_ok"] = d["call"] == "better" or (d["call"] == "no worse" and nearer)
    rep["halves_ok"] = "worse" not in rep["halves_call"]
    fb, fc = rep["fit_base"], rep["fit_cand"]
    rep["fit_ok"] = fb is None or fc is None or abs(fc - 1) <= abs(fb - 1) + 0.03
    rep["track_ok"] = bool(tr_cand.get("undervalued", 0) > tr_cand.get("fair", 0) > tr_cand.get("expensive", 0))
    rep["passes"] = all(rep[k] for k in ("ic_ok", "halves_ok", "fit_ok", "track_ok"))
    return rep


def method_gate(base_dir: str, cand_dir: str):
    """Both dirs scored (`score`); prints the Phase 3 method gate."""
    rep = method_gate_report(pd.read_parquet(os.path.join(base_dir, "scored.parquet")),
                             pd.read_parquet(os.path.join(cand_dir, "scored.parquet")),
                             track_record_rel(base_dir), track_record_rel(cand_dir))
    print(json.dumps(rep, indent=1, default=str))


def _resellable_returns(out_dir: str):
    """The build's split-free monthly returns, indexed, when it priced on resellable closes."""
    cache = os.path.join(out_dir, "load_resellable.pkl")
    if not os.path.exists(cache):
        return None
    import pickle
    total = os.path.join(out_dir, "total_returns.parquet")
    if FV_RETURNS == "total" and os.path.exists(total):
        import polars as pl
        return index_returns(pl.read_parquet(total))
    with open(cache, "rb") as fh:
        load_ = pickle.load(fh)
    if FV_RETURNS != "total":
        return index_returns(load_[7])
    if not any(f == "dividends_paid" for _, _, f in load_[0]):
        raise ValueError(f"{out_dir} was built without dividends: build it again, or set FV_RETURNS=price")
    rets = total_returns(load_[7], load_[0])
    rets.write_parquet(total)
    return index_returns(rets)


def score(out_dir: str):
    ch = _client()
    uni = pd.read_json(os.path.join(out_dir, "universe.jsonl"), lines=True, dtype={"sic": str})
    out = pd.read_json(os.path.join(out_dir, "outputs.jsonl"), lines=True)
    df = uni.merge(out, on="key")
    df["date"] = pd.to_datetime(df["date"])

    ret_idx = _resellable_returns(out_dir)
    if ret_idx is not None:
        def ret(sym, t0):
            return fwd_return(ret_idx, sym, pd.Timestamp(t0).date(), 12)
    else:
        fwd = ch.query_df(
            "SELECT symbol, dt, adj_close FROM eod_bars FINAL WHERE symbol IN %(s)s AND dt >= %(lo)s",
            parameters={"s": sorted(set(df.symbol)) + ["SPY"], "lo": str(df.date.min().date())},
        )
        fwd["dt"] = pd.to_datetime(fwd["dt"])
        fwd = fwd.sort_values(["symbol", "dt"])
        by = {s: (g.dt.values, g.adj_close.values) for s, g in fwd.groupby("symbol")}

    def ret_vendor(sym, t0):
        g = by.get(sym)
        if g is None:
            return None
        dts, px = g
        i0 = np.searchsorted(dts, np.datetime64(t0), side="right") - 1
        i1 = np.searchsorted(dts, np.datetime64(t0 + pd.Timedelta(days=HORIZON)), side="right") - 1
        if i0 < 0 or i1 <= i0 or px[i0] <= 0:
            return None
        return px[i1] / px[i0] - 1

    if ret_idx is None:
        ret = ret_vendor
    spy = {t: ret("SPY", t) for t in df.date.unique()}
    df["ret"] = [ret(s, t) for s, t in zip(df.symbol, df.date)]
    df["xret"] = df.ret - df.date.map(spy)
    df = df.dropna(subset=["xret"])
    # Winsorise the outcome: a handful of ten-baggers otherwise decide every mean.
    lo, hi = df.xret.quantile([0.01, 0.99])
    df["y"] = df.xret.clip(lo, hi)

    def up(col):
        v = df[col] / df.price - 1
        return v.where(df[col].notna() & (df[col] > 0))

    df["upside"] = up("fair_value")
    for arm in ("dcf", "own_multiples", "peer_multiples", "asset"):
        df[f"up_{arm}"] = up(arm)
    # What the blend would say without the +/-25% band around the multiples.
    arms = [("dcf", "dcf_weight"), ("own_multiples", "own_weight"),
            ("peer_multiples", "peer_weight"), ("asset", "asset_weight")]
    num = sum(df[a].fillna(0) * df[w].fillna(0) for a, w in arms)
    den = sum(df[w].fillna(0).where(df[a].notna(), 0) for a, w in arms)
    df["up_unclamped"] = (num / den / df.price - 1).where(den > 0)
    # Single-factor baselines: does the model beat a yield?
    for k in ("pe", "pfcf", "ps", "ev_ebitda"):
        df[f"yield_{k}"] = (1 / df[k]).where(df[k] > 0)

    def ic_table(col, frame=None):
        f = (frame if frame is not None else df).dropna(subset=[col])
        per = f.groupby("date").apply(lambda g: _spearman(g[col], g.y) if len(g) >= 30 else np.nan,
                                      include_groups=False).dropna()
        if per.empty:
            return None
        return {"ic": round(per.mean(), 4), "t": round(per.mean() / per.std(ddof=1) * math.sqrt(len(per)), 2),
                "pos": round((per > 0).mean(), 2), "dates": len(per), "obs": len(f)}

    def quintiles(col):
        f = df.dropna(subset=[col]).copy()
        f["q"] = f.groupby("date")[col].transform(lambda x: pd.qcut(x.rank(method="first"), 5, labels=False))
        t = f.groupby(["date", "q"]).y.mean().unstack().mean()
        return {f"Q{int(k) + 1}": round(v, 4) for k, v in t.items()} | {"Q5-Q1": round(t.iloc[-1] - t.iloc[0], 4)}

    rep = {"returns": FV_RETURNS if ret_idx is not None else "price", "obs": len(df), "dates": df.date.nunique(),
           "span": f"{df.date.min().date()} .. {df.date.max().date()}",
           "median_mcap_bn": round(df.mcap.median() / 1e9, 2),
           "with_fair_value": int(df.upside.notna().sum())}
    rep["ic"] = {c: ic_table(c) for c in
                 ["upside", "up_unclamped", "up_dcf", "up_own_multiples", "up_peer_multiples", "up_asset",
                  "yield_pe", "yield_pfcf", "yield_ps", "yield_ev_ebitda"]}
    rep["quintiles_upside"] = quintiles("upside")
    rep["quintiles_yield_pe"] = quintiles("yield_pe")
    # Calibration: does +40% upside mean more than +20%? Pooled slope, upside
    # clipped to +/-100%.
    f = df.dropna(subset=["upside"])
    x = f.upside.clip(-1, 1)
    rep["calibration_slope"] = round(float(np.polyfit(x, f.y, 1)[0]), 3)
    rep["buckets"] = {k: {"n": int(len(g)), "mean_xret": round(g.y.mean(), 4), "hit": round((g.y > 0).mean(), 3)}
                      for k, g in f.groupby(pd.cut(f.upside, [-np.inf, -0.3, -0.1, 0.1, 0.3, np.inf],
                                                   labels=["<-30%", "-30..-10", "-10..+10", "+10..+30", ">+30%"]),
                                            observed=True)}
    f = df.dropna(subset=["upside", "confidence_score"]).copy()
    f["ct"] = f.groupby("date").confidence_score.transform(
        lambda x: pd.qcut(x.rank(method="first"), 3, labels=["low", "mid", "high"]))
    rep["ic_by_confidence"] = {k: ic_table("upside", g) for k, g in f.groupby("ct", observed=True)}
    rep["ic_by_method"] = {k: ic_table("upside", g) for k, g in df.dropna(subset=["upside"]).groupby("method")
                           if len(g) >= 500}
    df["sic1"] = df.sic.astype(str).str[:2]
    # Sector-neutral: rank each signal and the outcome within its two-digit SIC
    # group on each date, then score the deviations. A value signal can look
    # predictive only because it buys cheap sectors that happened to rally;
    # this asks whether it picks the better stock inside a sector.
    def sector_neutral(col):
        f = df.dropna(subset=[col]).copy()
        grp = f.groupby(["date", "sic1"])
        f = f[grp[col].transform("size") >= 5]
        grp = f.groupby(["date", "sic1"])
        f["_x"] = grp[col].rank(pct=True) - 0.5
        f["_y"] = grp["y"].rank(pct=True) - 0.5
        per = f.groupby("date").apply(lambda g: g._x.corr(g._y) if len(g) >= 30 else np.nan,
                                      include_groups=False).dropna()
        if per.empty:
            return None
        t = per.mean() / per.std(ddof=1) * math.sqrt(len(per))
        return {"ic": round(per.mean(), 4), "t": round(t, 2),
                "pos": round((per > 0).mean(), 2), "dates": len(per), "obs": len(f)}
    rep["ic_sector_neutral"] = {c: sector_neutral(c) for c in
                                ["upside", "up_dcf", "up_own_multiples", "up_peer_multiples",
                                 "up_asset", "yield_pe", "yield_ps"]}
    from src.transform import book_lens as BL
    df["cohort"] = df.sic.astype(str).map(BL.cohort_of)
    rep["ic_by_cohort"] = {c: ic_table("upside", g) for c, g in df.groupby("cohort") if c}
    rep["ic_by_sic2_top"] = dict(sorted(((k, ic_table("upside", g)) for k, g in df.groupby("sic1") if len(g) >= 1500),
                                        key=lambda kv: -kv[1]["obs"] if kv[1] else 0)[:12])
    df.to_parquet(os.path.join(out_dir, "scored.parquet"))
    with open(os.path.join(out_dir, "report.json"), "w") as fh:
        json.dump(rep, fh, indent=1, default=str)
    print(json.dumps(rep, indent=1, default=str))


def _track_frame(out_dir: str, years: int = 3):
    """Three-year outcome of each verdict, relative to the average stock.

    Per date: each stock's return less the universe mean that date (the
    period's mega-cap run put every group behind SPY, which says nothing about
    the model), then averaged across dates so no one quarter dominates.
    """
    ch = _client()
    uni = pd.read_json(os.path.join(out_dir, "universe.jsonl"), lines=True, dtype={"sic": str})
    out = pd.read_json(os.path.join(out_dir, "outputs.jsonl"), lines=True)
    holds = [c for c in ("quality_hold", "profitability_hold") if c in out]
    cols = ["key", "verdict", "fair_value"] + holds
    df = uni.merge(out[cols], on="key").dropna(subset=["verdict"])
    df["date"] = pd.to_datetime(df["date"]).astype("datetime64[ns]")
    days = 365 * years
    ret_idx = _resellable_returns(out_dir)
    if ret_idx is None:
        px = ch.query_df(
            "SELECT symbol, dt, adj_close FROM eod_bars FINAL WHERE symbol IN %(s)s AND dt >= %(lo)s",
            parameters={"s": sorted(set(df.symbol)), "lo": str(df.date.min().date())},
        )
        px["dt"] = pd.to_datetime(px["dt"]).astype("datetime64[ns]")
        px = px.sort_values(["symbol", "dt"])
        by = {s: (g.dt.values, g.adj_close.values) for s, g in px.groupby("symbol")}

    def ret_vendor(sym, t0):
        g = by.get(sym)
        if g is None:
            return np.nan
        dts, p = g
        t1 = np.datetime64(t0 + pd.Timedelta(days=days))
        if t1 > dts[-1]:
            return np.nan
        i0 = np.searchsorted(dts, np.datetime64(t0), side="right") - 1
        i1 = np.searchsorted(dts, t1, side="right") - 1
        if i0 < 0 or i1 <= i0 or p[i0] <= 0:
            return np.nan
        return p[i1] / p[i0] - 1

    if ret_idx is not None:
        def ret(sym, t0):
            v = fwd_return(ret_idx, sym, pd.Timestamp(t0).date(), 12 * years, require_full=True)
            return np.nan if v is None else v
    else:
        ret = ret_vendor
    df["r"] = [ret(s, t) for s, t in zip(df.symbol, df.date)]
    df = df.dropna(subset=["r"])
    lo, hi = df.r.quantile([0.01, 0.99])
    df["r"] = df.r.clip(lo, hi)
    df["rel"] = df.r - df.groupby("date").r.transform("mean")
    df["beat"] = df.r > df.groupby("date").r.transform("median")
    # "held": an undervalued call the quality gate held at fair. The page quotes
    # its own record, not fair's, since it is a different group of stocks.
    held = df.get("quality_hold", pd.Series(False, index=df.index)).fillna(False).astype(bool)
    df["group"] = df.verdict.where(~held, "held")
    # "held_expensive": an expensive call the profitability gate held at fair.
    no = pd.Series(False, index=df.index)
    held_e = df.get("profitability_hold", no).fillna(False).astype(bool)
    df["group"] = df.group.where(~held_e, "held_expensive")
    return df


def track_record_rel(out_dir: str, years: int = 3) -> dict[str, float]:
    """Each verdict group's mean outcome relative to the average stock, as `track_record`
    prints it (the rate gate compares these)."""
    df = _track_frame(out_dir, years)
    return df.groupby(["date", "group"]).rel.mean().unstack().mean().to_dict()


#: Lower edges of the gap's groups, fair value / price - 1.
GAP_EDGES = [-1.0, -0.5, -0.1, 0.1, 0.5, 1.0, 2.0]


def gap_records(df: pd.DataFrame, years: int = 3) -> list[dict]:
    """What a gap of each size went on to be worth: averaged within a date, then
    across dates, like the verdicts' record. `clear`: two standard errors from
    the average stock's, allowing for outcomes that overlap."""
    f = df[(df.fair_value > 0) & (df.price > 0)]
    f = f.assign(g=pd.cut(f.fair_value / f.price - 1, GAP_EDGES + [math.inf], labels=GAP_EDGES, right=False))
    out = []
    for lo, g in f.groupby("g", observed=True):
        per = g.groupby("date")[["rel", "beat"]].mean()
        se = _overlap_se(per.rel, 4 * years - 1)
        out.append({"from": float(lo), "vs_average_pct": float(per.rel.mean() * 100),
                    "beat_median": float(per.beat.mean()), "sample": len(g),
                    "clear": bool(se and abs(per.rel.mean()) >= 2 * se)})
    return out


def gap_record(out_dir: str, years: int = 3):
    df = split_holdout(_track_frame(out_dir, years))[0]
    print(f"{years}y outcomes ({FV_RETURNS}), {df.date.min().date()}..{df.date.max().date()}, {df.date.nunique()} dates")
    for r in gap_records(df, years):
        print(f"    ({r['from'] * 100:.1f}, {r['vs_average_pct']:.1f}, {r['beat_median']:.3f}, {r['sample']:_}, "
              f"{str(r['clear']).lower()}),")


def track_record(out_dir: str, years: int = 3):
    """Three-year outcome of each verdict, relative to the average stock (`_track_frame`)."""
    df = _track_frame(out_dir, years)
    held = df.get("quality_hold", pd.Series(False, index=df.index)).fillna(False).astype(bool)
    no = pd.Series(False, index=df.index)
    held_e = df.get("profitability_hold", no).fillna(False).astype(bool)
    rel = df.groupby(["date", "group"]).rel.mean().unstack().mean()
    beat = df.groupby(["date", "group"]).beat.mean().unstack().mean()
    n = df.group.value_counts()
    print(f"{years}y outcomes, {df.date.min().date()}..{df.date.max().date()}, {df.date.nunique()} dates")
    for v in ("undervalued", "fair", "expensive", "held", "held_expensive"):
        if v in rel:
            print(f'        "{v}" => ({rel[v] * 100:.1f}, {beat[v]:.3f}, {int(n[v]):_}),')
    if held.any() or held_e.any():
        # The same run without the gate: held calls back as undervalued.
        ungated = df.verdict.where(~held, "undervalued").where(~held_e, "expensive")
        r0 = df.assign(g=ungated).groupby(["date", "g"]).rel.mean().unstack().mean()
        shown = ", ".join(f"{v} {r0[v] * 100:+.1f}" for v in ("undervalued", "fair", "expensive"))
        print(f"without the gate: {shown}")


# ---------------------------------------------------------------- valuation rating

VAL_FACTORS = ["p_fv", "p_ps", "p_fcf", "p_ey_adj"]


def simplex(step: float = 0.1) -> list[dict]:
    n = round(1 / step)
    out = []
    for a in range(n + 1):
        for b in range(n + 1 - a):
            for c in range(n + 1 - a - b):
                d = n - a - b - c
                out.append(dict(zip(VAL_FACTORS, (a * step, b * step, c * step, d * step))))
    return out


def value_percentiles(df: pd.DataFrame) -> pd.DataFrame:
    """The Valuation rating's inputs, as the live job builds them
    (transform/ratings/run.py `_value_inputs`)."""
    df = df.copy()
    df["sic2"] = df.sic.astype(str).str[:2]
    size = df.groupby(["date", "sic2"]).symbol.transform("size")
    df["sector"] = np.where(size >= 10, df.sic2, df.sic.astype(str).str[:1])
    df["p_fv"] = df.groupby("date").upside.rank(pct=True, method="max")
    for col, src in (("p_ps", "yield_ps"), ("p_fcf", "yield_pfcf"), ("p_ey", "yield_pe")):
        df[col] = df.groupby(["date", "sector"])[src].rank(pct=True, method="max")
    # The earnings yield net of what predicted growth explains, per date.
    df["_r"] = np.nan
    for _, idx in df.groupby("date").groups.items():
        g = df.loc[idx]
        ok = g.yield_pe.notna() & g.pred_growth.notna()
        if ok.sum() > 30:
            b = np.polyfit(g.pred_growth[ok], g.yield_pe[ok], 1)
            df.loc[ok[ok].index, "_r"] = g.yield_pe[ok] - np.polyval(b, g.pred_growth[ok])
    df["p_ey_adj"] = df.groupby("date")._r.rank(pct=True, method="max")
    return df.drop(columns="_r")


def blend(df: pd.DataFrame, w: dict) -> pd.Series:
    num = sum(df[k].fillna(0) * v for k, v in w.items())
    den = sum(df[k].notna() * v for k, v in w.items())
    return (num / den).where(den > 0)


def _sn_ic(df: pd.DataFrame, col: str) -> float:
    f = df.dropna(subset=[col, "y"])
    grp = f.groupby(["date", "sic2"])
    f = f[grp[col].transform("size") >= 5]
    grp = f.groupby(["date", "sic2"])
    x, y = grp[col].rank(pct=True) - 0.5, grp["y"].rank(pct=True) - 0.5
    per = pd.DataFrame({"x": x, "y": y, "date": f.date}).groupby("date").apply(
        lambda g: g.x.corr(g.y) if len(g) >= 30 else np.nan, include_groups=False).dropna()
    return float(per.mean()) if len(per) else float("nan")


def best_weights(df: pd.DataFrame, step: float = 0.1) -> dict:
    """The simplex point with the best sector-neutral IC on `df`; a blend with
    no data (NaN IC) never wins."""
    def ic(w):
        v = _sn_ic(df.assign(_b=blend(df, w)), "_b")
        return v if np.isfinite(v) else -np.inf
    # Weight on a factor with no data is renormalised away, so it would only
    # tie with the blend without it; such points are not candidates.
    empty = [k for k in VAL_FACTORS if not df[k].notna().any()]
    cands = [w for w in simplex(step) if all(w[k] == 0 for k in empty)] or simplex(step)
    return max(cands, key=ic)


def valuation(out_dir: str, oos_path: str):
    df = pd.read_parquet(os.path.join(out_dir, "scored.parquet"))
    g = pd.read_parquet(oos_path)[["date", "symbol", "pred_growth"]]
    df["date"] = pd.to_datetime(df.date)
    g["date"] = pd.to_datetime(g.date)
    df = value_percentiles(df.merge(g, on=["date", "symbol"], how="left"))
    years = sorted(df.date.dt.year.unique())
    rows = []
    for y in years[2:]:
        train = df[df.date < pd.Timestamp(y - 1, 1, 1)]   # 12-month outcomes closed
        test = df[df.date.dt.year == y]
        best = best_weights(train)
        rows.append((y, best, _sn_ic(test.assign(_b=blend(test, best)), "_b"), _sn_ic(test, "p_fv")))
        print(f"{y}: blend {rows[-1][2]:.4f} vs fair value alone {rows[-1][3]:.4f}  weights {best}")
    half = len(rows) // 2
    gain = [r[2] - r[3] for r in rows]
    print(f"mean OOS IC blend {np.mean([r[2] for r in rows]):.4f}, fair value {np.mean([r[3] for r in rows]):.4f}; "
          f"halves {np.mean(gain[:half]):+.4f} / {np.mean(gain[half:]):+.4f}")
    final = best_weights(df)
    keys = {"p_fv": "fv_upside", "p_ps": "ps_yield", "p_fcf": "fcf_yield", "p_ey_adj": "ey_growth_adj"}
    print("pub const WEIGHTS: [(&str, f64); 4] = [" +
          ", ".join(f'("{keys[k]}", {v:.1f})' for k, v in final.items()) + "];")


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd == "build":
        build(sys.argv[2])
    elif cmd == "run":
        run(sys.argv[2], sys.argv[3])
    elif cmd == "score":
        score(sys.argv[2])
    elif cmd == "track-record":
        track_record(sys.argv[2])
    elif cmd == "valuation":
        valuation(sys.argv[2], sys.argv[3])
    elif cmd == "gate":
        gate(sys.argv[2], sys.argv[3], sys.argv[4])
    elif cmd == "rate-gate":
        rate_gate(sys.argv[2], sys.argv[3])
    elif cmd == "method-gate":
        method_gate(sys.argv[2], sys.argv[3])
    elif cmd == "gap-record":
        gap_record(sys.argv[2])
    elif cmd == "final-exam":
        final_exam(sys.argv[2], sys.argv[3], sys.argv[4])
