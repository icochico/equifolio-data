"""Price-to-tangible-book justified by ROTE, fitted across each cohort daily.

A bank, lender or broker is valued on its balance sheet: in the 2011-2025
backtest log(P/TB) regressed on ROTE across the pooled 60-62 cohort ranked
12-month returns at IC 0.102 (t 5.9) against the multiples model's 0.045.
Life insurers fit on book excluding AOCI; P&C carriers add the loss ratio.
Spec: equifolio-api docs/superpowers/specs/2026-10-16-book-value-lens-design.md.
"""
from __future__ import annotations

import math

#: A cohort with fewer priced members on the day is not fitted.
MIN_COHORT = 30
ROTE_CLIP = (-0.5, 0.8)
LOSS_CLIP = (0.2, 1.5)


def cohort_of(sic: str | None) -> str:
    """'bank' (SIC 6000-6299), 'life' (6311), 'pc' (6320-6411 bar 6311), or ''."""
    try:
        n = int(str(sic).strip())
    except (TypeError, ValueError):
        return ""
    if 6000 <= n <= 6299:
        return "bank"
    if n == 6311:
        return "life"
    if 6320 <= n <= 6411:
        return "pc"
    return ""


def tangible_common(equity, preferred, goodwill, intangibles) -> float | None:
    """Equity less preferred stock, goodwill and intangibles; a missing line is
    zero. None when nothing tangible is left for the common."""
    if equity is None:
        return None
    tce = equity - (preferred or 0.0) - (goodwill or 0.0) - (intangibles or 0.0)
    return tce if tce > 0 else None


def rote(ni_ttm, tce_now, tce_prior) -> float | None:
    """Trailing income to common over average tangible common equity (the
    latest alone when a year-ago figure is missing)."""
    if ni_ttm is None or not tce_now or tce_now <= 0:
        return None
    avg = (tce_now + tce_prior) / 2 if tce_prior and tce_prior > 0 else tce_now
    return ni_ttm / avg


def fit(panel):
    """(symbol, justified_ptb, book_lens_resid_sd) for every fitted row.

    `panel`: symbol, cohort, price, tbvps, rote, loss_ratio. Per cohort,
    ordinary least squares of log(price / tbvps) on winsorised ROTE (and the
    loss ratio for 'pc'); the fitted multiple is exp of the fitted value.
    """
    import numpy as np
    import polars as pl

    out = []
    base = panel.filter(pl.col("cohort").is_in(["bank", "life", "pc"])
                        & (pl.col("tbvps") > 0) & (pl.col("price") > 0) & pl.col("rote").is_not_null())
    for key, g in base.group_by("cohort"):
        cohort = key[0] if isinstance(key, tuple) else key
        if cohort == "pc":
            g = g.filter(pl.col("loss_ratio").is_not_null())
        if g.height < MIN_COHORT:
            continue
        cols = [np.ones(g.height), g["rote"].clip(*ROTE_CLIP).to_numpy()]
        if cohort == "pc":
            cols.append(g["loss_ratio"].clip(*LOSS_CLIP).to_numpy())
        X = np.column_stack(cols)
        y = np.log((g["price"] / g["tbvps"]).to_numpy())
        beta, *_ = np.linalg.lstsq(X, y, rcond=None)
        fitted = X @ beta
        sd = float(np.std(y - fitted, ddof=X.shape[1])) if g.height > X.shape[1] else math.nan
        out.append(pl.DataFrame({"symbol": g["symbol"], "justified_ptb": np.exp(fitted),
                                 "book_lens_resid_sd": [sd] * g.height}))
    if not out:
        return pl.DataFrame(schema={"symbol": pl.Utf8, "justified_ptb": pl.Float64,
                                    "book_lens_resid_sd": pl.Float64})
    return pl.concat(out)
