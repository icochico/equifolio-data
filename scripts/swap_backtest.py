"""Tax-swap backtest: does ranking replacement stocks by outlook beat the closest look-alike?

Pure polars functions only; `main` (ClickHouse / ratings panel wiring) is added separately.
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
