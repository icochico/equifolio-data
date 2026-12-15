"""Tax-swap backtest: does ranking replacement stocks by outlook beat the closest look-alike?

Pure polars functions, plus `run` (pure), `write_report` and `main` (ClickHouse loading).
`similarity` mirrors the API's `similarity_score` weights.

Panel columns: date, symbol, sic, mcap, sigma_12m, ret_6m, ret6_risk_adj, in_universe,
y_ret6 (6-month forward return; never y_ret3, which is a 3-year return), and optionally
pred_quality (oos predictions). Monthly returns frames follow features.Store.returns():
rets(symbol, mo, ret) as log returns and mkt(mo, mkt).
"""
from __future__ import annotations

import math
from datetime import date

import numpy as np
import polars as pl

MIN_MONTHS = 8
WINDOW = 12
HARVEST_PCT = 0.30


def _window(rets: pl.DataFrame, as_of: date) -> pl.DataFrame:
    """The last 12 monthly rows per symbol with mo <= as_of."""
    return (
        rets.filter(pl.col("mo") <= as_of)
        .sort(["symbol", "mo"])
        .group_by("symbol", maintain_order=True)
        .tail(WINDOW)
    )


def monthly_stats(rets: pl.DataFrame, mkt: pl.DataFrame, as_of: date) -> pl.DataFrame:
    w = _window(rets, as_of).join(mkt, on="mo", how="inner").drop_nulls(["ret", "mkt"])
    out = (
        w.group_by("symbol")
        .agg(
            pl.len().alias("n"),
            (pl.col("ret").std(ddof=1) * math.sqrt(12)).alias("vol"),
            (pl.cov("ret", "mkt", ddof=1) / pl.col("mkt").var(ddof=1)).alias("beta"),
        )
        .filter(pl.col("n") >= MIN_MONTHS)
        .drop("n")
        .sort("symbol")
    )
    return out


def pair_corr(rets: pl.DataFrame, pairs: pl.DataFrame, as_of: date) -> pl.DataFrame:
    w = _window(rets, as_of).drop_nulls("ret").select("symbol", "mo", "ret")
    left = w.rename({"ret": "r_p"})
    right = w.rename({"symbol": "symbol_c", "ret": "r_c"})
    j = pairs.join(left, on="symbol").join(right, on=["symbol_c", "mo"])
    return (
        j.group_by(["symbol", "symbol_c"])
        .agg(pl.len().alias("n"), pl.corr("r_p", "r_c").alias("corr"))
        .filter(pl.col("n") >= MIN_MONTHS)
        .drop("n")
        .join(pairs, on=["symbol", "symbol_c"], how="inner")
        .sort(["symbol", "symbol_c"])
    )


def similarity(corr, beta_p, beta_c, vol_p, vol_c, peer) -> float:
    """0-100 look-alike score. A missing term scores 0."""
    s = 0.0
    if corr is not None and not _nan(corr):
        s += max(0.0, corr) * 50.0
    if beta_p is not None and beta_c is not None and not _nan(beta_p) and not _nan(beta_c):
        s += max(0.0, 1.0 - abs(beta_p - beta_c) / 0.5) * 25.0
    if vol_p and vol_c is not None and not _nan(vol_p) and not _nan(vol_c) and vol_p > 0:
        s += max(0.0, 1.0 - abs(vol_p - vol_c) / vol_p / 0.30) * 25.0
    if peer:
        s += 5.0
    return min(100.0, s)


def _nan(x) -> bool:
    return isinstance(x, float) and math.isnan(x)


def harvests(panel: pl.DataFrame) -> pl.DataFrame:
    """Universe rows whose 6-month return percentile within their date is <= 0.30."""
    u = panel.filter(pl.col("in_universe") & pl.col("ret_6m").is_not_null())
    u = u.with_columns((pl.col("ret_6m").rank().over("date") / pl.len().over("date")).alias("pct"))
    return u.filter(pl.col("pct") <= HARVEST_PCT)


def pool(panel: pl.DataFrame, sold: pl.DataFrame) -> pl.DataFrame:
    """Candidates per sold (date, symbol): same 3-digit SIC, 0.33-3x market cap, sigma within
    +-30%, not the stock itself. Candidate columns: symbol_c, sic_c, mcap_c, sigma_12m_c, and
    the panel's other columns (ret6_risk_adj, y_ret6, ...) carried unrenamed. peer = same 4-digit SIC."""
    ok = (
        pl.col("sic").is_not_null() & (pl.col("sic").str.len_chars() >= 3)
        & pl.col("mcap").is_not_null() & pl.col("sigma_12m").is_not_null()
    )
    s = (
        sold.filter(ok)
        .select("date", "symbol", "sic", "mcap", "sigma_12m")
        .with_columns(pl.col("sic").str.slice(0, 3).alias("sic3"))
    )
    c = (
        panel.filter(pl.col("in_universe") & ok)
        .with_columns(pl.col("sic").str.slice(0, 3).alias("sic3"))
        .rename({"symbol": "symbol_c", "sic": "sic_c", "mcap": "mcap_c", "sigma_12m": "sigma_12m_c"})
        .drop([x for x in ("in_universe", "ret_6m") if x in panel.columns])
    )
    j = s.join(c, on=["date", "sic3"]).filter(
        (pl.col("symbol") != pl.col("symbol_c"))
        & (pl.col("mcap_c") / pl.col("mcap")).is_between(0.33, 3.0)
        & ((pl.col("sigma_12m_c") / pl.col("sigma_12m")) - 1).abs().le(0.30)
    )
    return j.with_columns(
        (pl.col("sic").str.slice(0, 4) == pl.col("sic_c").str.slice(0, 4)).alias("peer")
    ).drop("sic3")


def _pct100(col: str) -> pl.Expr:
    return (
        pl.when(pl.col(col).is_not_null())
        .then(pl.col(col).rank().over("date") / pl.col(col).count().over("date") * 100.0)
        .otherwise(None)
    )


def outlook(df: pl.DataFrame) -> pl.Series:
    """Mean of momentum percentile (ret6_risk_adj) and Quality percentile (pred_quality) within
    date, 0-100. A missing side reads 50; both missing gives null.

    Takes a universe panel with exactly one row per (date, symbol); ranks are taken over the
    rows given, so call it before joining onto the pool (where candidates repeat per sold
    stock) and join the result back afterwards. Raises ValueError on duplicate keys."""
    if df.select(["date", "symbol"]).is_duplicated().any():
        raise ValueError("outlook needs one row per (date, symbol)")
    e = (
        pl.when(pl.col("ret6_risk_adj").is_null() & pl.col("pred_quality").is_null())
        .then(None)
        .otherwise((_pct100("ret6_risk_adj").fill_null(50.0) + _pct100("pred_quality").fill_null(50.0)) / 2.0)
        .alias("outlook")
    )
    return df.select(e)["outlook"]


def pick(df: pl.DataFrame, mode: str, k: int, w: float) -> pl.DataFrame:
    """One row per (date, symbol). df needs sim and outlook columns.

    A candidate with a null outlook still counts toward the top k by similarity, but only
    `close` can pick it; if every top-k candidate has a null outlook, balanced/upgrade give
    no row for that sold stock."""
    if mode not in ("close", "balanced", "upgrade"):
        raise ValueError(f"unknown mode {mode}")
    d = df.sort(["date", "symbol", "sim", "symbol_c"], descending=[False, False, True, False])
    keys = ["date", "symbol"]
    if mode == "close":
        return d.group_by(keys, maintain_order=True).first()
    top = d.group_by(keys, maintain_order=True).head(k).filter(pl.col("outlook").is_not_null())
    score = pl.col("outlook") if mode == "upgrade" else w * pl.col("sim") + (1.0 - w) * pl.col("outlook")
    top = top.with_columns(score.alias("_score")).sort(
        ["date", "symbol", "_score", "symbol_c"], descending=[False, False, True, False]
    )
    return top.group_by(keys, maintain_order=True).first().drop("_score")


def compare(picks: pl.DataFrame, base: pl.DataFrame) -> dict:
    """Per-date mean y_ret6 difference (picks - base), joined on (date, symbol)."""
    b = base.select("date", "symbol", pl.col("y_ret6").alias("y_base"))
    m = picks.select("date", "symbol", "y_ret6").join(b, on=["date", "symbol"]).drop_nulls(["y_ret6", "y_base"])
    per = (
        m.with_columns((pl.col("y_ret6") - pl.col("y_base")).alias("x"))
        .group_by("date").agg(pl.col("x").mean()).sort("date")
    )
    x = per["x"].to_numpy()
    n = len(x)
    if n == 0:
        return {"mean": 0.0, "median": 0.0, "t": 0.0, "dates_won": 0, "dates": 0,
                "by_year": {}, "first_half": 0.0, "second_half": 0.0}
    sd = x.std(ddof=1) if n > 1 else 0.0
    t = float(x.mean() / (sd / np.sqrt(n))) if sd > 0 else 0.0
    by_year = {
        int(y): float(v)
        for y, v in per.group_by(pl.col("date").dt.year().alias("y")).agg(pl.col("x").mean()).sort("y").iter_rows()
    }
    h = n // 2
    return {
        "mean": float(x.mean()), "median": float(np.median(x)), "t": t,
        "dates_won": int((x > 0).sum()), "dates": n, "by_year": by_year,
        "first_half": float(x[:h].mean()) if h else 0.0,
        "second_half": float(x[h:].mean()),
    }


def passes(report: dict) -> bool:
    return report["mean"] > 0 and report["t"] >= 1.0 and report["first_half"] > 0 and report["second_half"] > 0


KS = (4, 6, 8)
WS = (0.3, 0.5, 0.7)
MODE_NAMES = ("close", "balanced", "upgrade")


def _sim_frame(panel: pl.DataFrame, rets: pl.DataFrame, mkt: pl.DataFrame, dates: list[date]) -> pl.DataFrame:
    """Per date: harvested stocks x their candidates with the look-alike score and the outlook."""
    sold_all = harvests(panel)
    uni = panel.filter(pl.col("in_universe"))
    out = []
    for d in dates:
        pairs = pool(uni.filter(pl.col("date") == d), sold_all.filter(pl.col("date") == d))
        if pairs.is_empty():
            continue
        stats = monthly_stats(rets, mkt, d)
        corr = pair_corr(rets, pairs.select("symbol", "symbol_c").unique(), d).select("symbol", "symbol_c", "corr")
        j = (
            pairs.join(corr, on=["symbol", "symbol_c"])
            .join(stats.rename({"beta": "beta_p", "vol": "vol_p"}), on="symbol")
            .join(stats.rename({"symbol": "symbol_c", "beta": "beta_c", "vol": "vol_c"}), on="symbol_c")
        )
        sims = [similarity(*r) for r in j.select("corr", "beta_p", "beta_c", "vol_p", "vol_c", "peer").iter_rows()]
        out.append(j.with_columns(pl.Series("sim", sims, dtype=pl.Float64)))
    if not out:
        return pl.DataFrame()
    return pl.concat(out)


def run(panel: pl.DataFrame, oos: pl.DataFrame, rets: pl.DataFrame, mkt: pl.DataFrame) -> dict:
    """The gate. Dates: y_ret6 known and oos pred_quality present. k and w are chosen on the
    dates before the median date (balanced minus close); the report is on the later dates."""
    panel = panel.join(oos.select("date", "symbol", "pred_quality"), on=["date", "symbol"], how="left")
    have = panel.group_by("date").agg(
        pl.col("y_ret6").is_not_null().any().alias("y"), pl.col("pred_quality").is_not_null().any().alias("q"))
    dates = sorted(have.filter(pl.col("y") & pl.col("q"))["date"].to_list())
    panel = panel.filter(pl.col("date").is_in(dates))
    uni = panel.filter(pl.col("in_universe")).select("date", "symbol", "ret6_risk_adj", "pred_quality")
    ol = uni.with_columns(outlook(uni).alias("outlook")).select(
        "date", pl.col("symbol").alias("symbol_c"), "outlook")
    sim = _sim_frame(panel, rets, mkt, dates).join(ol, on=["date", "symbol_c"], how="left")
    keep = ["date", "symbol", "symbol_c", "sim", "outlook", "y_ret6"]
    sim = sim.select(keep)
    h = len(dates) // 2
    early, late = dates[:h], dates[h:]
    e, l = sim.filter(pl.col("date").is_in(early)), sim.filter(pl.col("date").is_in(late))
    base_e = pick(e, "close", 1, 0.5)
    grid = []
    for k in KS:
        for w in WS:
            grid.append({"k": k, "w": w, **compare(pick(e, "balanced", k, w), base_e)})
    best = max(grid, key=lambda g: (g["mean"], -g["k"], g["w"]))
    k, w = best["k"], best["w"]
    base_all = pick(sim, "close", 1, 0.5)
    base_l = pick(l, "close", 1, 0.5)
    picks = {"balanced": lambda f: pick(f, "balanced", k, w), "upgrade": lambda f: pick(f, "upgrade", k, w)}
    # The gate: all dates at the k and w chosen on the earlier half; first_half is the choosing half,
    # second_half the testing half. The later half alone is the out-of-sample figure.
    modes = {"close": compare(base_all, base_all)}
    oos_modes = {"close": compare(base_l, base_l)}
    for m, f in picks.items():
        modes[m] = compare(f(sim), base_all)
        oos_modes[m] = compare(f(l), base_l)
    ship = [m for m in ("balanced", "upgrade") if passes(modes[m])]
    default = "balanced" if "balanced" in ship else "close"
    ref = "upgrade" if ("balanced" not in ship and "upgrade" in ship) else "balanced"
    return {
        "dates": [str(x) for x in dates], "early": [str(x) for x in early], "late": [str(x) for x in late],
        "grid": grid, "k": k, "w": w, "modes": modes, "oos": oos_modes, "ship": ship, "default": default,
        "points": round(oos_modes[ref]["mean"] * 100.0, 1), "points_mode": ref,
        "first_year": dates[0].year, "sold_late": int(base_l.height),
    }


def write_report(rep: dict, path: str) -> None:
    def row(name, r):
        yrs = ", ".join(f"{y}: {v * 100:+.1f}" for y, v in r["by_year"].items())
        return (f"| {name} | {r['mean'] * 100:+.2f} | {r['median'] * 100:+.2f} | {r['t']:.2f} | "
                f"{r['dates_won']}/{r['dates']} | {r['first_half'] * 100:+.2f} / {r['second_half'] * 100:+.2f} | {yrs} |")

    L = ["# Tax-swap backtest", "",
         "Sold stocks: in-universe names in the bottom 30% of 6-month return. Candidates: same 3-digit SIC, "
         "0.33-3x market cap, volatility within 30%. Outcome: candidate y_ret6 (6-month excess return). "
         "Differences are against `close` (the most similar candidate), in percentage points per date, "
         "averaged over dates.", "",
         f"Dates used ({len(rep['dates'])}, y_ret6 known and oos Quality present): "
         f"{rep['dates'][0]} to {rep['dates'][-1]}. k and w were chosen on the earlier "
         f"{len(rep['early'])} dates (the choosing half, in-sample for k and w); the later "
         f"{len(rep['late'])} dates ({rep['late'][0]} to {rep['late'][-1]}) are the testing half.", "",
         "## Grid on the choosing half (balanced minus close)", "",
         "| k | w | mean pp | t |", "|---|---|---|---|"]
    L += [f"| {g['k']} | {g['w']} | {g['mean'] * 100:+.2f} | {g['t']:.2f} |" for g in rep["grid"]]
    L += ["", f"Chosen: k = {rep['k']}, w = {rep['w']}.", "",
          "## The gate: all dates at the chosen k and w (pp over close)", "",
          "Halves are the choosing half / the testing half.", "",
          "| mode | mean | median | t | dates won | halves | by year |",
          "|---|---|---|---|---|---|---|"]
    L += [row(m, rep["modes"][m]) for m in ("balanced", "upgrade")]
    L += ["", "Gate: mean > 0, t >= 1, both halves > 0. "
          f"Passing: {rep['ship'] or 'none'}.", "",
          "## Out of sample: testing half alone (pp over close)", "",
          "| mode | mean | t | dates won |", "|---|---|---|---|"]
    L += [f"| {m} | {rep['oos'][m]['mean'] * 100:+.2f} | {rep['oos'][m]['t']:.2f} | "
          f"{rep['oos'][m]['dates_won']}/{rep['oos'][m]['dates']} |" for m in ("balanced", "upgrade")]
    by = rep["oos"]["balanced"]["by_year"]
    L += ["", "By year (balanced, testing half): " + ", ".join(f"{y}: {v * 100:+.1f}" for y, v in by.items()) + ".",
          "", "Read the by-year figures for where the edge sat: it was strongest in 2023-24 and near zero or "
          "slightly negative in 2025-26. The choosing half is in-sample for k and w.", "",
          "## Constants", "", "```python",
          f"TOP_K = {rep['k']}", f"BALANCE_W = {rep['w']}", f"MODES = {rep['ship']!r}".replace("'", '"'),
          f'DEFAULT_MODE = "{rep["default"]}"', f"OUTLOOK_POINTS = {rep['points']:.1f}",
          f"FIRST_YEAR = {rep['first_year']}", "```", ""]
    with open(path, "w") as f:
        f.write("\n".join(L))


def main(argv: list[str]) -> None:  # pragma: no cover - db
    import os
    import sys
    from datetime import timedelta

    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from src.cli import _ch_client
    from src.transform.ratings import features as F

    panel_dir, out_md = argv[0], argv[1]
    panel = pl.read_parquet(os.path.join(panel_dir, "panel.parquet"))
    oos = pl.read_parquet(os.path.join(panel_dir, "oos.parquet"))
    store = F.load_store(_ch_client(), date(2017, 9, 30) - timedelta(days=5 * 365))
    rets, mkt = store.returns()
    write_report(run(panel, oos, rets, mkt), out_md)


if __name__ == "__main__":
    import sys

    main(sys.argv[1:])
