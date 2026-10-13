"""Fit the Overview ratings to what happened next, out of sample.

    python scripts/ratings_fit.py build OUT        # point-in-time panel (slow; cached)
    python scripts/ratings_fit.py fit OUT          # walk-forward fit, report, fitted.yaml
    python scripts/ratings_fit.py write-config OUT # install fitted.yaml into ratings.yaml

The panel's inputs come from `src.transform.ratings.features.features_at`,
the function the daily job runs, on each quarter end from 2017-09-30. Statement
figures are visible from their first filing, and ratios 75 days after their
period end. The targets are in `targets.py`.

Each rating is fitted on standardised inputs (centre = median, scale =
IQR/1.349 over the training rows):
- Growth: ridge on next-year revenue growth.
- Quality: ridge on the future-profitability percentile.
- Health: L2 logistic on 24-month distress.

Walk-forward by calendar year: a test year's model is trained only on dates
whose outcome window closed before 1 January of that year, and every figure in
the report comes from those out-of-sample predictions. The shipped
coefficients are a final fit on every labelled row.

Known limits are in the spec, §10: survivorship in eod_bars, the distress
proxy, a single credit cycle.
"""
from __future__ import annotations

import copy
import json
import math
import os
import sys
from datetime import date, timedelta

import numpy as np
import polars as pl
import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from src.transform.ratings import features as F  # noqa: E402
from src.transform.ratings import model as M  # noqa: E402
from src.transform.ratings import targets as T  # noqa: E402

START = date(2017, 9, 30)
TARGET = {"growth": ("y_growth", 365 + F.RATIO_LAG_DAYS, 2019),
          "quality": ("y_quality", 3 * 365, 2021),
          "health": ("y_distress", T.DISTRESS_DAYS, 2020)}
BASELINES = {"growth": [("growth_score", 1), ("rev_growth_ttm", 1)],
             "quality": [("profitability_score", 1)],
             "health": [("financial_health_score", -1), ("altman_z_score", -1)]}
LAMBDAS = [1e-3, 1e-2, 1e-1, 1.0, 10.0]


def quarter_ends(start: date, end: date) -> list[date]:
    out, y, m = [], start.year, start.month
    while True:
        d = date(y, m, 31 if m in (3, 12) else 30)
        if d > end:
            return out
        if d >= start:
            out.append(d)
        m += 3
        if m > 12:
            y, m = y + 1, m - 12


# ---------------------------------------------------------------- numerics

def ridge(X: np.ndarray, y: np.ndarray, lam: float):
    n, k = X.shape
    xm, ym = X.mean(0), y.mean()
    Xc, yc = X - xm, y - ym
    b = np.linalg.solve(Xc.T @ Xc / n + lam * np.eye(k), Xc.T @ yc / n)
    return float(ym - xm @ b), b


def logistic(X: np.ndarray, y: np.ndarray, lam: float, iters: int = 50):
    n, k = X.shape
    A = np.hstack([np.ones((n, 1)), X])
    w = np.zeros(k + 1)
    w[0] = math.log(max(y.mean(), 1e-6) / max(1 - y.mean(), 1e-6))
    P = lam * np.eye(k + 1)
    P[0, 0] = 0.0
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(A @ w, -50, 50)))
        g = A.T @ (p - y) / n + P @ w
        H = (A * (p * (1 - p))[:, None]).T @ A / n + P
        step = np.linalg.solve(H, g)
        w -= step
        if np.abs(step).max() < 1e-8:
            break
    return float(w[0]), w[1:]


def auc(score: np.ndarray, label: np.ndarray) -> float:
    pos, neg = score[label == 1], score[label == 0]
    if not len(pos) or not len(neg):
        return float("nan")
    ranks = pl.Series(np.concatenate([pos, neg])).rank("average").to_numpy()
    return float((ranks[: len(pos)].sum() - len(pos) * (len(pos) + 1) / 2) / (len(pos) * len(neg)))


def spearman_by_date(df: pl.DataFrame, col: str, target: str):
    per = []
    for _, g in df.drop_nulls([col, target]).group_by("date"):
        if g.height >= 30:
            per.append(g.select(pl.corr(col, target, method="spearman")).item())
    per = [p for p in per if p is not None and math.isfinite(p)]
    if len(per) < 2:
        return None
    m, s = float(np.mean(per)), float(np.std(per, ddof=1))
    return {"ic": round(m, 4), "t": round(m / s * math.sqrt(len(per)), 2) if s else None, "dates": len(per)}


def walk_forward_years(dates, horizon_days, first_test_year):
    years = sorted({d.year for d in dates if d.year >= first_test_year})
    out = []
    for y in years:
        cut = date(y, 1, 1)
        train = [d for d in dates if (cut - d).days >= horizon_days]
        test = [d for d in dates if d.year == y]
        if train and test:
            out.append((y, train, test))
    return out


# ---------------------------------------------------------------- build

def build(out: str):
    from src.cli import _ch_client

    os.makedirs(out, exist_ok=True)
    ch = _ch_client()
    store = F.load_store(ch, START - timedelta(days=5 * 365))
    data_end = store.prices["wk"].max()
    frames = []
    for d in quarter_ends(START, data_end - timedelta(days=30)):
        f = F.features_at(store, d, ratio_lag_days=F.RATIO_LAG_DAYS)
        uni = f.filter(pl.col("in_universe"))["symbol"].to_list()
        t = (T.growth_target(store, d, F.RATIO_LAG_DAYS)
             .join(T.quality_target(store, d, uni), on="symbol", how="full", coalesce=True)
             .join(T.distress_target(store, d, data_end), on="symbol", how="full", coalesce=True)
             .join(T.excess_return(store, d, 3, uni).rename({"y_ret": "y_ret3"}), on="symbol",
                   how="full", coalesce=True))
        frames.append(f.join(t, on="symbol", how="left").with_columns(pl.lit(d).alias("date")))
        print(f"{d}: {f.height:,} symbols, {len(uni):,} in universe", file=sys.stderr)
    pl.concat(frames, how="diagonal_relaxed").write_parquet(os.path.join(out, "panel.parquet"))


# ---------------------------------------------------------------- fit

def _design(panel: pl.DataFrame, rating: dict):
    """Per date, model.prepare (sector percentiles and medians are per date)."""
    parts = []
    for _, g in panel.group_by("date", maintain_order=True):
        p = M.prepare(g, rating, g["in_universe"])
        parts.append(p.with_columns(g["date"].alias("date"), g["in_universe"].alias("in_universe")))
    return pl.concat(parts)


def _fit_one(name: str, rating: dict, X: np.ndarray, y: np.ndarray, Xv=None, yv=None):
    """Fit, choosing lambda on the validation rows by the rating's own metric."""
    fitter = logistic if name == "health" else ridge
    best = None
    for lam in LAMBDAS if Xv is not None else [1e-2]:
        b0, b = fitter(X, y, lam)
        if Xv is None:
            return b0, b, lam
        z = b0 + Xv @ b
        m = auc(z, yv) if name == "health" else float(pl.DataFrame({"z": z, "y": yv}).select(
            pl.corr("z", "y", method="spearman")).item())
        if best is None or m > best[0]:
            best = (m, b0, b, lam)
    return best[1], best[2], best[3]


def _standardise(prep: pl.DataFrame, rating: dict, rows: pl.Series):
    keys = [i["key"] for i in rating["inputs"]]
    tr = prep.filter(rows)
    centers, scales = {}, {}
    for k in keys:
        col = tr[k].drop_nulls()
        c = float(col.median()) if col.len() else 0.0
        iqr = float(col.quantile(0.75) - col.quantile(0.25)) if col.len() else 1.0
        s = iqr / 1.349 if iqr > 1e-12 else (float(col.std()) if col.len() > 1 else 1.0) or 1.0
        centers[k], scales[k] = c, s
    return centers, scales


def _matrix(prep: pl.DataFrame, rating: dict, centers, scales):
    return np.column_stack([(prep[i["key"]].to_numpy() - centers[i["key"]]) / scales[i["key"]]
                            for i in rating["inputs"]])


def _install(rating: dict, b0: float, b, centers, scales) -> dict:
    r = copy.deepcopy(rating)
    r["intercept"] = round(b0, 6)
    for inp, coef in zip(r["inputs"], b):
        inp["coef"], inp["center"], inp["scale"] = round(float(coef), 6), round(centers[inp["key"]], 6), \
            round(scales[inp["key"]], 6)
    return r


def fit(out: str):
    spec = M.load_spec()
    panel = pl.read_parquet(os.path.join(out, "panel.parquet"))
    report, fitted, oos_all = {}, copy.deepcopy(spec), []
    for name, rating in spec["ratings"].items():
        ycol, horizon, first = TARGET[name]
        sub = panel.filter(pl.col("in_universe") & ~(pl.col("is_lender") if rating["exclude_lenders"] else pl.lit(False)))
        keep = sub.select("date", "symbol", pl.col(ycol).alias("y"), "y_ret3",
                          *[pl.col(b).alias(f"base_{b}") for b, _ in BASELINES[name]])
        prep = _design(sub, rating).join(keep, on=["date", "symbol"], how="left")
        prep = prep.filter(pl.col("coverage") >= rating["min_coverage"])
        dates = sorted(set(prep["date"].to_list()))
        oos, lambda_last = [], 1e-2
        for year, train, test in walk_forward_years(dates, horizon, first):
            tr_rows = prep["date"].is_in(train) & prep["y"].is_not_null()
            centers, scales = _standardise(prep, rating, tr_rows)
            tr = prep.filter(tr_rows)
            val_dates = [d for d in train if d.year == max(t.year for t in train)]
            fit_part = tr.filter(~pl.col("date").is_in(val_dates))
            val_part = tr.filter(pl.col("date").is_in(val_dates))
            Xf, yf = _matrix(fit_part, rating, centers, scales), fit_part["y"].to_numpy()
            Xv, yv = _matrix(val_part, rating, centers, scales), val_part["y"].to_numpy()
            _, _, lam = _fit_one(name, rating, Xf, yf, Xv, yv) if len(yv) else (0, 0, 1e-2)
            lambda_last = lam
            fitter = logistic if name == "health" else ridge
            b0, b = fitter(_matrix(tr, rating, centers, scales), tr["y"].to_numpy(), lam)
            installed = _install(rating, b0, b, centers, scales)
            te = prep.filter(pl.col("date").is_in(test))
            for _, g in te.group_by("date", maintain_order=True):
                s = M.score(g, installed, g["in_universe"])
                oos.append(g.select("date", "symbol", "y", "y_ret3", *[f"base_{b}" for b, _ in BASELINES[name]])
                           .with_columns(s["prediction"].alias("pred"), s["score"].alias("score"),
                                         pl.lit(year).alias("year")))
        o = pl.concat(oos) if oos else pl.DataFrame()
        report[name] = _evaluate(name, o)
        report[name]["lambda_last"] = lambda_last if oos else 1e-2
        # final fit on everything labelled
        rows = prep["y"].is_not_null()
        centers, scales = _standardise(prep, rating, rows)
        lab = prep.filter(rows)
        lam = report[name].get("lambda_last", 1e-2)
        b0, b = (logistic if name == "health" else ridge)(_matrix(lab, rating, centers, scales),
                                                          lab["y"].to_numpy(), lam)
        fitted["ratings"][name] = _install(rating, b0, b, centers, scales)
        report[name]["coefficients"] = {i["key"]: i["coef"] for i in fitted["ratings"][name]["inputs"]}
        report[name]["rated_share"] = round(prep.height / max(sub.height, 1), 3)
        oos_all.append(o.select("date", "symbol", pl.col("pred").alias(f"pred_{name}"),
                                pl.col("score").alias(f"score_{name}")) if o.height else None)
    joined = None
    for o in filter(lambda x: x is not None, oos_all):
        joined = o if joined is None else joined.join(o, on=["date", "symbol"], how="full", coalesce=True)
    if joined is not None:
        joined.write_parquet(os.path.join(out, "oos.parquet"))
    fitted["fitted"] = str(date.today())
    with open(os.path.join(out, "fitted.yaml"), "w") as fh:
        yaml.safe_dump(fitted, fh, sort_keys=False)
    with open(os.path.join(out, "report.json"), "w") as fh:
        json.dump(report, fh, indent=1, default=str)
    print(json.dumps(report, indent=1, default=str))


def _bands(o: pl.DataFrame, col: str):
    o = o.drop_nulls(["score", col]).with_columns(
        pl.col("score").map_elements(M.label_for, return_dtype=pl.Utf8).alias("label"))
    return {r["label"]: {"n": r["n"], "mean": round(r["m"], 4)} for r in
            o.group_by("label").agg(pl.len().alias("n"), pl.col(col).mean().alias("m")).iter_rows(named=True)}


def _evaluate(name: str, o: pl.DataFrame) -> dict:
    o = o.filter(pl.col("y").is_not_null()) if not o.is_empty() else o  # unfinished windows carry no label
    if o.is_empty():
        return {"gate": "FAIL", "why": "no out-of-sample rows"}
    rep = {"oos_rows": o.height, "years": sorted(set(o["year"].to_list()))}
    if name == "health":
        y = o["y"].to_numpy()
        rep["auc"] = round(auc(o["pred"].to_numpy(), y), 4)
        rep["base_rate"] = round(float(y.mean()), 4)
        for b, sign in BASELINES[name]:
            m = o.drop_nulls(f"base_{b}")
            rep[f"auc_{b}"] = round(auc(sign * m[f"base_{b}"].to_numpy(), m["y"].to_numpy()), 4) if m.height else None
            mm = m.drop_nulls("pred")
            rep[f"auc_model_on_{b}_rows"] = round(auc(mm["pred"].to_numpy(), mm["y"].to_numpy()), 4)
        rep["bands"] = _bands(o, "y")
        vp, ex = rep["bands"].get("very_poor", {}).get("mean"), rep["bands"].get("excellent", {}).get("mean")
        beats = all(rep[f"auc_model_on_{b}_rows"] > (rep[f"auc_{b}"] or 0) for b, _ in BASELINES[name])
        rep["gate"] = "PASS" if beats and vp is not None and ex is not None and vp >= 3 * max(ex, 1e-4) else "FAIL"
    else:
        rep["ic"] = spearman_by_date(o, "pred", "y")
        for b, sign in BASELINES[name]:
            m = o.drop_nulls(f"base_{b}").with_columns((sign * pl.col(f"base_{b}")).alias("_b"))
            rep[f"ic_{b}"] = spearman_by_date(m, "_b", "y")
            rep[f"ic_model_on_{b}_rows"] = spearman_by_date(m, "pred", "y")
        rep["bands"] = _bands(o, "y")
        beats = all((rep[f"ic_model_on_{b}_rows"] or {}).get("ic", -1) > (rep[f"ic_{b}"] or {}).get("ic", 1)
                    for b, _ in BASELINES[name])
        if name == "quality":
            r = _bands(o, "y_ret3")
            rep["bands_ret3"] = r
            spread = (r.get("excellent", {}).get("mean", 0) or 0) - (r.get("very_poor", {}).get("mean", 0) or 0)
            rep["ret3_spread_top_bottom"] = round(spread, 4)
            beats = beats and spread >= 0
        rep["gate"] = "PASS" if beats else "FAIL"
    return rep


def write_config(out: str):
    with open(os.path.join(out, "fitted.yaml")) as fh:
        fitted = yaml.safe_load(fh)
    fitted["model_version"] = int(M.load_spec().get("model_version") or 0) + 1
    header = open(M.SPEC_PATH.with_suffix(".yaml.header")).read()
    with open(M.SPEC_PATH, "w") as fh:
        fh.write(header)
        yaml.safe_dump(fitted, fh, sort_keys=False)
    rep = json.load(open(os.path.join(out, "report.json")))
    os.makedirs("docs/ratings", exist_ok=True)
    with open("docs/ratings/fit-report.md", "w") as fh:
        fh.write(f"# Ratings fit, model_version {fitted['model_version']} ({fitted['fitted']})\n\n"
                 "Generated by `scripts/ratings_fit.py`. Out of sample, walk-forward by year.\n\n"
                 "```json\n" + json.dumps(rep, indent=1) + "\n```\n")


if __name__ == "__main__":
    {"build": build, "fit": fit, "write-config": write_config}[sys.argv[1]](sys.argv[2])
