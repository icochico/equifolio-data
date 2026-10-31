"""The daily Overview ratings job: today's inputs, the fitted models, a row per
symbol and rating in `ratings` (job `compute:ratings`, after the price family).
"""
from __future__ import annotations

import bisect
import json
import math
from datetime import date, timedelta

import polars as pl

from src.transform.ratings import features as F
from src.transform.ratings import model as M

#: Why a lender has no rating, per rating (the others rate lenders like anyone).
NOT_RATED_LENDER = {
    "health": "Banks, insurers and other lenders: regulatory capital is not in filings",
    "quality": "Banks, insurers and other lenders: gross profit and return on capital do not describe a lender",
}
NOT_RATED_COVERAGE = "Too few of its inputs are filed"
#: Health reads market inputs, and only resellable prices may feed them (spec §12).
NOT_RATED_NO_PRICE = "No resellable price on file (IEX, SEC fails-to-deliver or a 13F mark)"
#: Momentum needs a trend to rate: eight monthly returns in the year
#: (prices.MIN_MOMENTUM_MONTHS), never one imputed at a sector median.
NOT_RATED_SHORT_HISTORY = "Under nine months of resellable prices"
#: On Momentum, beside its input: the two figures it is the ratio of, weight 0,
#: so the API can say it in words ("up 30% in six months against the median
#: company, on 20% annual swings").
MOMENTUM_CONTEXT = [("ret_6m", "Six-month return against the median company"),
                    ("sigma_12m", "Annual volatility")]
YIELDS = ["ps_yield", "fcf_yield", "earnings_yield"]
#: A factor-shaped marker on an insurer's Growth (SIC 63xx): its revenue is net of
#: what it cedes to reinsurers, so a change in reinsurance moves it apart from its
#: premiums (LMND: revenue +65% guided, earned premium +32%). Weight 0; the API words it.
INSURER_NOTE = "insurer_revenue"
#: On a lender's or insurer's valuation_inputs: a revenue multiple does not value
#: a financial company (they are valued on book), so the API makes no call from one.
FINANCIAL_MARKER = "financial"
#: On a rating served by an insurer model: the API shows that model's track record.
INSURER_MODEL = "insurer_model"


def _marker(key: str, label: str, period_end) -> dict:
    return {"key": key, "label": label, "unit": "", "value": None, "pct": None,
            "period_end": period_end, "impact": 0.0, "imputed": False}


def _clean(v):
    return None if v is None or (isinstance(v, float) and not math.isfinite(v)) else v


def _value_inputs(feats: pl.DataFrame, growth_pred: dict[str, float]) -> dict[str, list[dict]]:
    uni = feats["in_value_universe"]
    yf = feats.select("symbol", "sic", *YIELDS)
    p = M.prepare(yf, {"inputs": [{"key": k, "lo": -10.0, "hi": 10.0, "transform": "sector_pct"}
                                  for k in YIELDS]}, uni)
    # Earnings yield net of what growth explains, across the value universe:
    # a fast grower's low yield is not by itself expensive.
    xs = [(growth_pred.get(s), e) for s, e, u in zip(p["symbol"], p["earnings_yield"], uni) if u]
    xs = [(g, e) for g, e in xs if g is not None and e is not None]
    slope = icept = 0.0
    if len(xs) > 30:
        gm = sum(g for g, _ in xs) / len(xs)
        em = sum(e for _, e in xs) / len(xs)
        var = sum((g - gm) ** 2 for g, _ in xs)
        slope = sum((g - gm) * (e - em) for g, e in xs) / var if var else 0.0
        icept = em - slope * gm
    resid = [None if growth_pred.get(s) is None or e is None else e - (icept + slope * growth_pred[s])
             for s, e in zip(p["symbol"], p["earnings_yield"])]
    ref = sorted(r for r, u in zip(resid, uni) if u and r is not None)
    out = {}
    for i, s in enumerate(p["symbol"]):
        fs = [{"key": k, "label": k, "unit": "frac", "value": _clean(feats[k][i]),
               "pct": _clean(p[f"{k}__raw"][i]) if feats[k][i] is not None else None,
               "period_end": feats["period_end"][i], "impact": 0.0, "imputed": feats[k][i] is None}
              for k in YIELDS]
        r = resid[i]
        fs.append({"key": "ey_growth_adj", "label": "ey_growth_adj", "unit": "frac", "value": None,
                   "pct": (bisect.bisect_right(ref, r) / len(ref)) if (r is not None and ref) else None,
                   "period_end": feats["period_end"][i], "impact": 0.0, "imputed": r is None})
        out[s] = fs
    return out


def fitted(rating: dict) -> bool:
    """Whether the fit has installed this rating's coefficients. An unfitted one
    scores every company alike, so it is not served (a candidate in the spec
    before its first fit)."""
    if rating.get("link") == "scorecard":
        return True
    if any(t.get("coef") for t in rating.get("tiers") or []):
        return True
    return any(i.get("coef") for i in rating["inputs"])


def rows_for(feats: pl.DataFrame, spec: dict, as_of: date) -> list[tuple]:
    """One row per symbol and served rating. A rating with `applies_to: insurer`
    (SIC 63xx) is scored among insurers and served under its `served_as` name in
    place of the general model, which skips insurers for that card."""
    ver = int(spec.get("model_version") or 0)
    uni = feats["in_universe"]
    insurer = (feats["is_insurer"] if "is_insurer" in feats.columns
               else feats["sic"].fill_null("").str.starts_with("63")).fill_null(False)
    by_insurer_model = {r.get("served_as", n) for n, r in spec["ratings"].items() if r.get("applies_to") == "insurer"}
    rows, growth_pred = [], {}
    for name, rating in spec["ratings"].items():
        if not fitted(rating):
            continue
        applies, served = rating.get("applies_to"), rating.get("served_as", name)
        u = (uni & insurer) if applies == "insurer" else uni
        prep = M.prepare(feats, rating, u)
        sc = M.score(prep, rating, u)
        if name == "growth":
            growth_pred = {s: p for s, p, v in zip(sc["symbol"], sc["prediction"], sc["score"]) if v is not None}
        for i, sym in enumerate(sc["symbol"]):
            if (applies == "insurer") != bool(insurer[i]) and (applies == "insurer" or served in by_insurer_model):
                continue
            lender = rating.get("exclude_lenders") and feats["is_lender"][i]
            unpriced = (served == "health" and rating.get("link") != "scorecard"
                        and "price" in feats.columns and feats["price"][i] is None)
            short = (served == "momentum" and "ret6_risk_adj" in feats.columns
                     and feats["ret6_risk_adj"][i] is None)
            score = None if (lender or unpriced or short) else _clean(sc["score"][i])
            reason = (NOT_RATED_LENDER.get(served, NOT_RATED_LENDER["health"]) if lender
                      else NOT_RATED_NO_PRICE if unpriced
                      else NOT_RATED_SHORT_HISTORY if short
                      else "" if score is not None else NOT_RATED_COVERAGE)
            factors = []
            if not lender:
                for inp in rating["inputs"]:
                    k = inp["key"]
                    raw = feats[k][i] if k in feats.columns else None
                    factors.append({"key": k, "label": inp.get("label", k), "unit": inp.get("unit", ""),
                                    "value": _clean(raw),
                                    "pct": _clean(prep[k][i]) if inp.get("transform") == "sector_pct" else None,
                                    "period_end": feats["period_end"][i],
                                    "impact": round(sc[f"imp__{k}"][i], 6), "imputed": prep[f"{k}__raw"][i] is None})
                factors.sort(key=lambda f: -abs(f["impact"]))
                if served == "growth" and (feats["sic"][i] or "").startswith("63"):
                    m = _marker(INSURER_NOTE, "Insurer revenue", feats["period_end"][i])
                    # 1.0: its growth inputs were read from premiums, not revenue.
                    if "growth_on_premiums" in feats.columns and feats["growth_on_premiums"][i]:
                        m["value"] = 1.0
                    factors.append(m)
                if applies == "insurer":
                    factors.append(_marker(INSURER_MODEL, rating.get("link", ""), feats["period_end"][i]))
                if served == "momentum":
                    for k, label in MOMENTUM_CONTEXT:
                        m = _marker(k, label, feats["period_end"][i])
                        m["unit"] = "frac"
                        m["value"] = _clean(feats[k][i]) if k in feats.columns else None
                        factors.append(m)
            rows.append((sym, served, as_of, score, None if lender else _clean(sc["prediction"][i]),
                         ver, reason, json.dumps(factors)))
    lenders = {s for s, l in zip(feats["symbol"], feats["is_lender"]) if l}
    for sym, fs in _value_inputs(feats, growth_pred).items():
        if sym in lenders:
            fs = fs + [{"key": FINANCIAL_MARKER, "label": "Financial company", "unit": "", "value": None,
                        "pct": None, "period_end": None, "impact": 0.0, "imputed": False}]
        rows.append((sym, "valuation_inputs", as_of, None, None, ver, "", json.dumps(fs)))
    return rows


#: Companies with a recent Piotroski score, as a share of companies with recently filed
#: revenue, below which metric_values is taken to be mid-rewrite (about 1.2 when settled).
MIN_METRIC_COVERAGE = 0.9


def unsettled_reason(writers: int, recent_symbols: int, filers: int) -> str | None:
    """Why the ratings must not run now, or None. A metrics run used to delete
    its symbols and re-insert them metric by metric, leaving metric_values
    nearly empty for tens of minutes (market_cap covered 14 symbols once).
    `compute` also holds the compute lock, so this is the fallback for a
    writer outside it. The coverage test is relative to the filers, which the
    metrics run does not rewrite: a fixed floor passed a rewrite 40% done."""
    if writers:
        return f"metric_values is being written ({writers} insert(s) running)"
    if filers and recent_symbols < MIN_METRIC_COVERAGE * filers:
        return (f"metric_values covers {recent_symbols:,} companies against {filers:,} recent filers: "
                "mid-rewrite")
    return None


COLUMNS = ["symbol", "rating", "as_of", "score", "prediction", "model_version", "not_rated_reason", "factors"]


def _settled(ch) -> str | None:  # pragma: no cover - db
    writers = ch.query("SELECT count() FROM system.processes WHERE query ILIKE 'INSERT INTO metric_values%' "
                       "OR query ILIKE 'ALTER TABLE metric_values%' OR query ILIKE 'TRUNCATE%metric_values%'"
                       ).result_rows[0][0]
    recent = ch.query("SELECT uniqExact(symbol) FROM metric_values WHERE metric = 'piotroski_f_score' "
                      "AND dt >= today() - 200").result_rows[0][0]
    filers = ch.query("SELECT uniqExact(symbol) FROM financials_std WHERE field = 'revenue' "
                      "AND period_end >= today() - 200").result_rows[0][0]
    return unsettled_reason(writers, recent, filers)


def compute(ch, as_of: date) -> int:  # pragma: no cover - db
    # The compute lock serialises this with compute:metrics and price-analytics:
    # it waits for a running metrics job instead of reading its half-written table.
    from src.load.compute import _exclusive

    with _exclusive("ratings"):
        why = _settled(ch)
        if why:
            raise RuntimeError(f"[ratings] not run: {why}; yesterday's ratings stand")
        store = F.load_store(ch, as_of - timedelta(days=4 * 365))
        why = _settled(ch)  # again: the load takes a while
        if why:
            raise RuntimeError(f"[ratings] not run: {why} during the load; yesterday's ratings stand")
    return _write(ch, store, as_of)


def _write(ch, store, as_of: date) -> int:  # pragma: no cover - db
    feats = F.features_at(store, as_of, ratio_lag_days=0).filter(
        pl.col("rev_ttm").is_not_null() | pl.col("mcap").is_not_null())
    rows = rows_for(feats, M.load_spec(), as_of)
    ch.insert("ratings", rows, column_names=COLUMNS)
    print(f"[ratings] {as_of}: {len(rows):,} rows for {feats.height:,} symbols", flush=True)
    return len(rows)
