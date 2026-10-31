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
- Momentum: ridge on the next six months' return against the median company,
  gated against the plain six-month return the pentagon used before.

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
          "health": ("y_distress", T.DISTRESS_DAYS, 2020),
          "quality_insurer": ("y_quality_ins", 3 * 365, 2021),
          "health_insurer": ("y_distress", T.DISTRESS_DAYS, 2020),
          "momentum": ("y_ret6", 184, 2019)}
BASELINES = {"growth": [("growth_score", 1), ("rev_growth_ttm", 1)],
             "quality": [("profitability_score", 1)],
             "health": [("financial_health_score", -1), ("altman_z_score", -1)],
             "quality_insurer": [("roe", 1)],
             "health_insurer": [],
             "momentum": [("ret_6m", 1)]}
LAMBDAS = [1e-3, 1e-2, 1e-1, 1.0, 10.0]
DEFAULT_LAMBDA = 1e-2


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


def logistic(X: np.ndarray, y: np.ndarray, lam: float, iters: int = 100):
    """L2-penalised logistic regression (intercept unpenalised) by Newton's
    method with a backtracking line search on the penalised loss. Plain Newton
    diverges on heavy-tailed inputs: it did on a fold of the panel."""
    n, k = X.shape
    A = np.hstack([np.ones((n, 1)), X])
    w = np.zeros(k + 1)
    w[0] = math.log(max(y.mean(), 1e-6) / max(1 - y.mean(), 1e-6))
    pen = np.full(k + 1, lam)
    pen[0] = 1e-10

    def loss(v):
        z = A @ v
        return float(np.mean(np.logaddexp(0, z) - y * z) + 0.5 * pen @ (v * v))

    cur = loss(w)
    for _ in range(iters):
        p = 1 / (1 + np.exp(-np.clip(A @ w, -50, 50)))
        g = A.T @ (p - y) / n + pen * w
        H = (A * (p * (1 - p))[:, None]).T @ A / n + np.diag(pen)
        step = np.linalg.lstsq(H, g, rcond=None)[0]
        t = 1.0
        while t > 1e-6:
            nxt = loss(w - t * step)
            if nxt <= cur - 1e-4 * t * float(g @ step):
                break
            t /= 2
        w, prev, cur = w - t * step, cur, nxt
        if abs(prev - cur) < 1e-12 or np.abs(t * step).max() < 1e-8:
            break
    return float(w[0]), w[1:]


def fit_signed(fitter, X: np.ndarray, y: np.ndarray, lam: float, signs):
    """Fit, then drop the input whose coefficient contradicts its expected
    sign most and refit, until none does (sign 0 = free). A scorecard must
    not say more debt makes a company safer, whatever the collinearity in the
    sample. Returns coefficients for every input, 0 for the dropped ones."""
    active = list(range(X.shape[1]))
    while True:
        b0, b = fitter(X[:, active], y, lam) if active else (fitter(np.zeros((len(y), 0)), y, lam))
        full = np.zeros(X.shape[1])
        full[active] = b
        bad = [(abs(full[j]), j) for j in active if signs[j] and full[j] * signs[j] < 0]
        if not bad:
            return b0, full
        active.remove(max(bad)[1])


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
    data_end = store.monthly["mo"].max()
    frames = []
    for d in quarter_ends(START, data_end - timedelta(days=30)):
        f = F.features_at(store, d, ratio_lag_days=F.RATIO_LAG_DAYS)
        uni = f.filter(pl.col("in_universe"))["symbol"].to_list()
        t = (T.growth_target(store, d, F.RATIO_LAG_DAYS)
             .join(T.quality_target(store, d, uni), on="symbol", how="full", coalesce=True)
             .join(T.distress_target(store, d, data_end), on="symbol", how="full", coalesce=True)
             .join(T.quality_target_insurer(store, d, f.filter(pl.col("in_universe") & pl.col("is_insurer"))["symbol"].to_list()),
                   on="symbol", how="full", coalesce=True)
             .join(T.excess_return(store, d, 3, uni).rename({"y_ret": "y_ret3"}), on="symbol",
                   how="full", coalesce=True)
             .join(T.forward_excess(store, d, 6, uni), on="symbol", how="full", coalesce=True)
             .join(T.forward_excess(store, d, 12, uni), on="symbol", how="full", coalesce=True))
        frames.append(f.join(t, on="symbol", how="left").with_columns(pl.lit(d).alias("date")))
        print(f"{d}: {f.height:,} symbols, {len(uni):,} in universe", file=sys.stderr)
    pl.concat(frames, how="diagonal_relaxed").write_parquet(os.path.join(out, "panel.parquet"))


def relabel(out: str):
    """Recompute y_distress on an existing panel (the inputs are unchanged)."""
    from src.cli import _ch_client

    path = os.path.join(out, "panel.parquet")
    panel = pl.read_parquet(path)
    store = F.load_store(_ch_client(), START - timedelta(days=5 * 365))
    data_end = store.monthly["mo"].max()
    labels = pl.concat([T.distress_target(store, d, data_end).with_columns(pl.lit(d).alias("date"))
                        for d in sorted(set(panel["date"].to_list()))], how="vertical_relaxed")
    panel = panel.drop("y_distress").join(labels, on=["date", "symbol"], how="left")
    panel.write_parquet(path)
    print(f"relabelled {labels.height:,} rows", file=sys.stderr)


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
    if len(y) == 0 or Xv is None or len(yv) == 0:  # the first fold has no year to hold out
        return None, None, DEFAULT_LAMBDA
    signs = _signs(rating) if rating else [0] * X.shape[1]
    best = None
    for lam in LAMBDAS:
        b0, b = fit_signed(fitter, X, y, lam, signs)
        if Xv is None:
            return b0, b, lam
        m = _val_metric(name, b0 + Xv @ b, yv)
        if best is None or m > best[0]:
            best = (m, b0, b, lam)
    return best[1], best[2], best[3]


def scale_anchors(relative: list, base_rate: float) -> list:
    """Probability anchors from anchors stated as multiples of the base rate,
    so a change in the label's frequency does not tilt every band."""
    return [[round(x * base_rate, 6), s] for x, s in relative]


def _signs(rating: dict) -> list[int]:
    return [int(i.get("sign", 0)) for i in rating["inputs"]]


def _val_metric(name: str, z: np.ndarray, yv: np.ndarray) -> float:
    """What lambda is chosen for, on the held-out year (higher is better):
    health, AUC; quality, a rank score, Spearman; growth, read through
    absolute anchors, minus the squared error, since shrinkage that keeps the
    ranking still pulls every company toward the average."""
    if name == "health":
        return auc(z, yv)
    if name == "growth":
        return -float(np.mean((z - yv) ** 2))
    return float(pl.DataFrame({"z": z, "y": yv}).select(pl.corr("z", "y", method="spearman")).item())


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


def _fit_model(name: str, rating: dict, fit_part: pl.DataFrame, val_part: pl.DataFrame, all_part: pl.DataFrame,
               centers, scales):
    """Choose lambda on (fit_part, val_part), fit on all_part, install. A rating
    with size `tiers` gets a fit per tier, on that tier's rows. Returns the
    installed rating and the lambdas chosen."""
    fitter = logistic if name == "health" else ridge
    signs = _signs(rating)

    def one(fp, vp, ap):
        _, _, lam = _fit_one(name, rating, _matrix(fp, rating, centers, scales), fp["y"].to_numpy(),
                             _matrix(vp, rating, centers, scales), vp["y"].to_numpy())
        b0, b = fit_signed(fitter, _matrix(ap, rating, centers, scales), ap["y"].to_numpy(), lam, signs)
        return b0, b, lam

    tiers = rating.get("tiers") or []
    if not tiers:
        b0, b, lam = one(fit_part, val_part, all_part)
        return _install(rating, b0, b, centers, scales), [lam]
    installed, lams = _install(rating, 0.0, [0.0] * len(rating["inputs"]), centers, scales), []
    keyed = lambda df: df.with_columns(pl.Series("_tier", M.tier_index(rating, df[M.TIER_COL].to_list()), dtype=pl.Int32))  # noqa: E731
    fp, vp, ap = keyed(fit_part), keyed(val_part), keyed(all_part)
    for k, t in enumerate(installed["tiers"]):
        sel = lambda df: df.filter(pl.col("_tier") == k)  # noqa: E731
        b0, b, lam = one(sel(fp), sel(vp), sel(ap))
        t["intercept"] = round(b0, 6)
        t["coef"] = {i["key"]: round(float(c), 6) for i, c in zip(rating["inputs"], b)}
        lams.append(lam)
    return installed, lams


def fit(out: str):
    # RATINGS_FIT_SPEC fits a candidate spec without touching the shipped one.
    spec = M.load_spec(os.environ.get("RATINGS_FIT_SPEC") or None)
    panel = pl.read_parquet(os.path.join(out, "panel.parquet"))
    report, fitted, oos_all = {}, copy.deepcopy(spec), []
    for name, rating in spec["ratings"].items():
        ycol, horizon, first = TARGET[name]
        if rating.get("anchors_relative"):
            # The base rate of the population this rating is fitted on and rates.
            labelled = panel.filter(pl.col("in_universe") & pl.col(ycol).is_not_null()
                                    & ~(pl.col("is_lender") if rating["exclude_lenders"] else pl.lit(False)))
            if name == "health":
                labelled = labelled.filter(pl.col("price").is_not_null())
            base = float(labelled[ycol].mean())
            rating = dict(rating, anchors=scale_anchors(rating["anchors_relative"], base))
            report.setdefault(name, {})["anchors_base_rate"] = round(base, 4)
        sub = panel.filter(pl.col("in_universe") & ~(pl.col("is_lender") if rating["exclude_lenders"] else pl.lit(False)))
        if rating.get("applies_to") == "insurer":
            sub = sub.filter(pl.col("is_insurer"))
        if name == "health":  # rated only where a resellable price is on file (run.py), so fitted there too
            sub = sub.filter(pl.col("price").is_not_null())
        keep = sub.select("date", "symbol", pl.col(ycol).alias("y"), "y_ret3",
                          *[pl.col(b).alias(f"base_{b}") for b, _ in BASELINES[name]])
        prep = _design(sub, rating).join(keep, on=["date", "symbol"], how="left")
        prep = prep.filter(pl.col("coverage") >= rating["min_coverage"])
        dates = sorted(set(prep["date"].to_list()))
        oos, lambda_last = [], [DEFAULT_LAMBDA]
        for year, train, test in walk_forward_years(dates, horizon, first):
            tr_rows = prep["date"].is_in(train) & prep["y"].is_not_null()
            centers, scales = _standardise(prep, rating, tr_rows)
            tr = prep.filter(tr_rows)
            val_dates = [d for d in train if d.year == max(t.year for t in train)]
            fit_part = tr.filter(~pl.col("date").is_in(val_dates))
            val_part = tr.filter(pl.col("date").is_in(val_dates))
            if rating.get("link") == "scorecard":  # published points: scored and judged, never fitted
                installed, lambda_last = rating, []
            else:
                installed, lambda_last = _fit_model(name, rating, fit_part, val_part, tr, centers, scales)
            te = prep.filter(pl.col("date").is_in(test))
            for _, g in te.group_by("date", maintain_order=True):
                s = M.score(g, installed, g["in_universe"])
                # A scorecard predicts health (high = sound); its AUC is read against distress.
                pred = (1 - s["prediction"]) if rating.get("link") == "scorecard" else s["prediction"]
                oos.append(g.select("date", "symbol", "y", "y_ret3", *[f"base_{b}" for b, _ in BASELINES[name]])
                           .with_columns(pred.alias("pred"), s["score"].alias("score"),
                                         pl.lit(year).alias("year")))
        o = pl.concat(oos) if oos else pl.DataFrame()
        report[name] = {**report.get(name, {}), **_evaluate(name, o)}
        report[name]["lambda_last"] = lambda_last
        # final fit on everything labelled; lambda chosen with the latest labelled year held out
        rows = prep["y"].is_not_null()
        centers, scales = _standardise(prep, rating, rows)
        lab = prep.filter(rows)
        last = lab["date"].dt.year().max()
        if rating.get("link") == "scorecard":
            final = rating
        else:
            final, _ = _fit_model(name, rating, lab.filter(pl.col("date").dt.year() < last),
                                  lab.filter(pl.col("date").dt.year() == last), lab, centers, scales)
        fitted["ratings"][name] = final
        report[name]["coefficients"] = (
            {t["name"]: t["coef"] for t in final["tiers"]} if final.get("tiers")
            else {i["key"]: i.get("coef", i.get("weight")) for i in final["inputs"]})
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
    return {r["label"]: {"n": r["n"], "mean": round(r["m"], 4), "median": round(r["md"], 4)} for r in
            o.group_by("label").agg(pl.len().alias("n"), pl.col(col).mean().alias("m"),
                                    pl.col(col).median().alias("md")).iter_rows(named=True)}


def _evaluate(name: str, o: pl.DataFrame) -> dict:
    o = o.filter(pl.col("y").is_not_null()) if not o.is_empty() else o  # unfinished windows carry no label
    if o.is_empty():
        return {"gate": "FAIL", "why": "no out-of-sample rows"}
    rep = {"oos_rows": o.height, "years": sorted(set(o["year"].to_list()))}
    if name.startswith("health"):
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
            # Judged on medians (user decision, 2026-10-13): a handful of 10x
            # rallies among weak businesses (2023's AI and space names) decide a mean.
            med = (r.get("excellent", {}).get("median", 0) or 0) - (r.get("very_poor", {}).get("median", 0) or 0)
            rep["ret3_median_spread_top_bottom"] = round(med, 4)
            beats = beats and med >= 0
        if name == "momentum":
            # Its Excellent band must have done better than its Very Poor one.
            ex = (rep["bands"].get("excellent") or {}).get("mean")
            vp = (rep["bands"].get("very_poor") or {}).get("mean")
            rep["ret6_spread_top_bottom"] = None if ex is None or vp is None else round(ex - vp, 4)
            beats = beats and ex is not None and vp is not None and ex > vp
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
    {"build": build, "relabel": relabel, "fit": fit, "write-config": write_config}[sys.argv[1]](sys.argv[2])
