"""The Overview ratings' transform: inputs in, a 0..100 score out.

One function chain, used by both the daily job (`run.py`) and the offline fit
(`scripts/ratings_fit.py`), so the coefficients are applied to exactly the
transform they were fitted on.

    prepare: clip each input to its bounds -> optional sector percentile ->
             impute a missing input at its sector's median in the universe
             (falling back to the universe median, then the fitted centre) ->
             coverage = share of the inputs present, weighted by |coef|
    score:   standardise with the fitted centre and scale -> z = intercept +
             sum(coef * x) -> link (identity | logistic | rank) -> anchors

A rating may have size `tiers` (by its `tier_by` input), each with its own intercept
and coefficients over the shared inputs and scaling: growth persists in
large companies and fades in small ones, which one set of coefficients
cannot say. A company with no market cap takes the smallest tier.

Polars and the standard library only: the production image has no numpy.
"""
from __future__ import annotations

import bisect
import math
import statistics
from pathlib import Path

import polars as pl
import yaml

SPEC_PATH = Path(__file__).resolve().parents[3] / "metrics" / "config" / "ratings.yaml"
LABELS = [(80, "excellent"), (60, "good"), (40, "neutral"), (20, "poor")]
#: A SIC-2 sector smaller than this in the universe borrows its SIC-1 group.
MIN_SECTOR = 10


def load_spec(path: Path | None = None) -> dict:
    with open(path or SPEC_PATH) as fh:
        return yaml.safe_load(fh)


def label_for(score: float) -> str:
    for floor, name in LABELS:
        if score >= floor:
            return name
    return "very_poor"


def interpolate(anchors: list[list[float]], x: float) -> float:
    """Piecewise-linear through `anchors` ([[x, score], ...], x ascending),
    clamped to the end scores."""
    if x <= anchors[0][0]:
        return float(anchors[0][1])
    if x >= anchors[-1][0]:
        return float(anchors[-1][1])
    for (x0, y0), (x1, y1) in zip(anchors, anchors[1:]):
        if x0 <= x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return float(anchors[-1][1])


def _groups(code: str) -> tuple[str, str, str]:
    """The reference groups a company belongs to: its SIC-2, its division, all."""
    return (code[:2], code[:1] or "?", "*")


def _sectors(sic: list[str | None], universe: list[bool]) -> list[str]:
    """SIC-2; where that has under MIN_SECTOR universe members, the whole SIC-1
    division (every member, the big SIC-2 groups included); where that is still
    too small, the universe ("*"). Pooling only the small SIC-2 groups under a
    digit left a company alone in its group, first whatever its value."""
    size: dict[str, int] = {}
    for s, u in zip(sic, universe):
        if u:
            for g in _groups(s or ""):
                size[g] = size.get(g, 0) + 1
    out = []
    for s in sic:
        two, one, _ = _groups(s or "")
        out.append(two if size.get(two, 0) >= MIN_SECTOR else one if size.get(one, 0) >= MIN_SECTOR else "*")
    return out


def _fitted_tiers(rating: dict) -> list[dict]:
    return [t for t in rating.get("tiers") or [] if t.get("coef")]


def _weights(rating: dict) -> list[float]:
    if rating.get("link") == "scorecard":
        return [float(i.get("weight", 1.0)) for i in rating["inputs"]]
    tiers = _fitted_tiers(rating)
    if tiers:
        w = [sum(abs(t["coef"].get(i["key"], 0.0)) for t in tiers) / len(tiers) for i in rating["inputs"]]
    else:
        w = [abs(i.get("coef", 0.0)) for i in rating["inputs"]]
    return w if any(w) else [1.0] * len(w)


#: The column `prepare` carries a rating's tier value in (its `tier_by` input).
TIER_COL = "_tier_by"


def tier_index(rating: dict, values: list) -> list[int]:
    """The size tier of each company by the rating's `tier_by` value (TTM
    revenue for Growth; 0 when it is missing). A tier's upper bound is `max`
    (`max_mcap` in specs before tiers could be set by revenue)."""
    tiers = rating.get("tiers") or []
    out = []
    for m in values:
        k = 0
        if m is not None:
            for k, t in enumerate(tiers):
                bound = t.get("max", t.get("max_mcap"))
                if bound is None or m < bound:
                    break
        out.append(k)
    return out


def prepare(feats: pl.DataFrame, rating: dict, universe: pl.Series) -> pl.DataFrame:
    uni = universe.to_list()
    sic = feats["sic"].to_list()
    sector = _sectors(sic, uni)
    by = rating.get("tier_by", "mcap")
    out: dict[str, list] = {"symbol": feats["symbol"].to_list(), "sector": sector,
                            TIER_COL: feats[by].to_list() if by in feats.columns else [None] * len(uni)}
    present = [[False] * len(uni) for _ in rating["inputs"]]
    for j, inp in enumerate(rating["inputs"]):
        key, lo, hi = inp["key"], inp["lo"], inp["hi"]
        raw = feats[key].to_list() if key in feats.columns else [None] * len(uni)
        vals = [None if v is None or not math.isfinite(v) else min(max(v, lo), hi) for v in raw]
        if inp.get("transform") == "sector_pct":
            ref: dict[str, list[float]] = {}
            for v, code, u in zip(vals, sic, uni):
                if u and v is not None:
                    for g in _groups(code or ""):
                        ref.setdefault(g, []).append(v)
            for lst in ref.values():
                lst.sort()
            vals = [None if v is None or not ref.get(s) else bisect.bisect_right(ref[s], v) / len(ref[s])
                    for v, s in zip(vals, sector)]
        med: dict[str, list[float]] = {}
        for v, code, u in zip(vals, sic, uni):
            if u and v is not None:
                for g in _groups(code or ""):
                    med.setdefault(g, []).append(v)
        all_u = [v for v, u in zip(vals, uni) if u and v is not None]
        fallback = statistics.median(all_u) if all_u else inp.get("center", 0.0)
        sec_med = {s: statistics.median(lst) for s, lst in med.items()}
        out[f"{key}__raw"] = vals
        out[key] = [v if v is not None else sec_med.get(s, fallback) for v, s in zip(vals, sector)]
        present[j] = [v is not None for v in vals]
    w = _weights(rating)
    out["coverage"] = [sum(wj for wj, p in zip(w, col) if p) / sum(w) for col in zip(*present)] \
        if present and uni else []
    return pl.DataFrame(out, schema_overrides={k: pl.Float64 for k in out if k not in ("symbol", "sector")})


def _scorecard(prepared: pl.DataFrame, rating: dict) -> pl.DataFrame:
    """A published scorecard, for a rating with too few outcomes to fit (insurer
    Health): each input's points map its value to 0..100, and the score is the
    weighted mean of the inputs present. A missing input is left out, never
    imputed; impact is the input's pull from 50, as a share of the weight present."""
    n = prepared.height
    num, den = [0.0] * n, [0.0] * n
    subs: dict[str, list] = {}
    for inp in rating["inputs"]:
        w = float(inp.get("weight", 1.0))
        raw = prepared[f"{inp['key']}__raw"].to_list()
        sub = [None if v is None else interpolate(inp["points"], v) for v in raw]
        subs[inp["key"]] = sub
        for i, v in enumerate(sub):
            if v is not None:
                num[i] += w * v
                den[i] += w
    floor = rating.get("min_coverage", 0.6)
    cov = prepared["coverage"].to_list()
    sc = [num[i] / den[i] if den[i] and cov[i] >= floor else None for i in range(n)]
    imps = {f"imp__{inp['key']}": [0.0 if v is None or not den[i] else float(inp.get("weight", 1.0)) * (v - 50) / den[i] / 100
                                   for i, v in enumerate(subs[inp["key"]])] for inp in rating["inputs"]}
    return pl.DataFrame({"symbol": prepared["symbol"], "z": [None if v is None else v / 100 for v in sc],
                         "prediction": [None if v is None else v / 100 for v in sc], "score": sc, **imps},
                        schema_overrides={"score": pl.Float64, "z": pl.Float64, "prediction": pl.Float64})


def score(prepared: pl.DataFrame, rating: dict, universe: pl.Series) -> pl.DataFrame:
    if rating.get("link") == "scorecard":
        return _scorecard(prepared, rating)
    n = prepared.height
    tiers = _fitted_tiers(rating)
    tier = tier_index(rating, prepared[TIER_COL].to_list() if TIER_COL in prepared.columns else [None] * n) \
        if tiers else [0] * n
    z = [tiers[t]["intercept"] if tiers else rating.get("intercept", 0.0) for t in tier]
    imps: dict[str, list[float]] = {}
    orient = rating.get("orientation", 1)
    for inp in rating["inputs"]:
        key = inp["key"]
        coefs = [tiers[t]["coef"].get(key, 0.0) for t in tier] if tiers else [inp.get("coef", 0.0)] * n
        c, s = inp.get("center", 0.0), inp.get("scale", 1.0) or 1.0
        terms = [b * (x - c) / s for b, x in zip(coefs, prepared[key].to_list())]
        z = [a + b for a, b in zip(z, terms)]
        imps[f"imp__{key}"] = [orient * t for t in terms]
    link = rating["link"]
    if link == "logistic":
        pred = [1 / (1 + math.exp(-max(min(v, 50.0), -50.0))) for v in z]
    else:
        pred = list(z)
    if link == "rank":
        ref = sorted(v for v, u in zip(z, universe.to_list()) if u)
        sc = [100.0 * bisect.bisect_right(ref, v) / len(ref) if ref else None for v in z]
    else:
        sc = [interpolate(rating["anchors"], p) for p in pred]
    floor = rating.get("min_coverage", 0.6)
    sc = [v if cov >= floor else None for v, cov in zip(sc, prepared["coverage"].to_list())]
    return pl.DataFrame({"symbol": prepared["symbol"], "z": z, "prediction": pred, "score": sc, **imps},
                        schema_overrides={"score": pl.Float64})
