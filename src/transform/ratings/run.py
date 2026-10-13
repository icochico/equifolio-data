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
YIELDS = ["ps_yield", "fcf_yield", "earnings_yield"]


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


def rows_for(feats: pl.DataFrame, spec: dict, as_of: date) -> list[tuple]:
    ver = int(spec.get("model_version") or 0)
    uni = feats["in_universe"]
    rows, growth_pred = [], {}
    for name, rating in spec["ratings"].items():
        prep = M.prepare(feats, rating, uni)
        sc = M.score(prep, rating, uni)
        if name == "growth":
            growth_pred = {s: p for s, p, v in zip(sc["symbol"], sc["prediction"], sc["score"]) if v is not None}
        for i, sym in enumerate(sc["symbol"]):
            lender = rating.get("exclude_lenders") and feats["is_lender"][i]
            score = None if lender else _clean(sc["score"][i])
            reason = NOT_RATED_LENDER.get(name, NOT_RATED_LENDER["health"]) if lender \
                else ("" if score is not None else NOT_RATED_COVERAGE)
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
            rows.append((sym, name, as_of, score, None if lender else _clean(sc["prediction"][i]),
                         ver, reason, json.dumps(factors)))
    for sym, fs in _value_inputs(feats, growth_pred).items():
        rows.append((sym, "valuation_inputs", as_of, None, None, ver, "", json.dumps(fs)))
    return rows


#: Fewer companies than this with a recent metric means metric_values is mid-rewrite.
MIN_METRIC_SYMBOLS = 3000


def unsettled_reason(writers: int, recent_symbols: int) -> str | None:
    """Why the ratings must not run now, or None. compute:metrics deletes a
    run's symbols and re-inserts them metric by metric, so for tens of minutes
    metric_values is nearly empty (market_cap covered 14 symbols once);
    ratings struck then would rate everyone on imputed sector medians."""
    if writers:
        return f"metric_values is being written ({writers} insert(s) running)"
    if recent_symbols < MIN_METRIC_SYMBOLS:
        return f"metric_values covers {recent_symbols:,} companies, under {MIN_METRIC_SYMBOLS:,}: mid-rewrite"
    return None


COLUMNS = ["symbol", "rating", "as_of", "score", "prediction", "model_version", "not_rated_reason", "factors"]


def compute(ch, as_of: date) -> int:  # pragma: no cover - db
    writers = ch.query("SELECT count() FROM system.processes WHERE query ILIKE 'INSERT INTO metric_values%' "
                       "OR query ILIKE 'ALTER TABLE metric_values%'").result_rows[0][0]
    recent = ch.query("SELECT uniqExact(symbol) FROM metric_values WHERE metric = 'piotroski_f_score' "
                      "AND dt >= today() - 200").result_rows[0][0]
    why = unsettled_reason(writers, recent)
    if why:
        raise RuntimeError(f"[ratings] not run: {why}; yesterday's ratings stand")
    store = F.load_store(ch, as_of - timedelta(days=4 * 365))
    feats = F.features_at(store, as_of, ratio_lag_days=0).filter(
        pl.col("rev_ttm").is_not_null() | pl.col("mcap").is_not_null())
    rows = rows_for(feats, M.load_spec(), as_of)
    ch.insert("ratings", rows, column_names=COLUMNS)
    print(f"[ratings] {as_of}: {len(rows):,} rows for {feats.height:,} symbols", flush=True)
    return len(rows)
