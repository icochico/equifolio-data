import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("fvb", Path("scripts/fv_backtest.py"))
FVB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FVB)


def test_simplex_weights_sum_to_one():
    ws = FVB.simplex(0.5)
    assert all(abs(sum(w.values()) - 1) < 1e-9 for w in ws)
    assert len(ws) == 10  # C(2+3, 3)


def test_blend_renormalises_over_present_factors():
    df = pd.DataFrame({"p_fv": [0.8], "p_ps": [np.nan], "p_fcf": [0.4], "p_ey_adj": [np.nan]})
    w = {"p_fv": 0.5, "p_ps": 0.2, "p_fcf": 0.3, "p_ey_adj": 0.0}
    assert FVB.blend(df, w).iloc[0] == pytest.approx((0.5 * 0.8 + 0.3 * 0.4) / 0.8)


def test_sector_percentiles_rank_within_sector():
    df = pd.DataFrame({"date": ["d"] * 20, "symbol": [f"S{i}" for i in range(20)],
                       "sic": ["3571"] * 10 + ["2834"] * 10, "upside": np.linspace(-1, 1, 20),
                       "yield_ps": list(range(10)) * 2, "yield_pfcf": 1.0, "yield_pe": 1.0, "pred_growth": 0.1})
    out = FVB.value_percentiles(df)
    assert out.loc[9, "p_ps"] == 1.0 and out.loc[19, "p_ps"] == 1.0


def test_weight_search_ignores_a_factor_with_no_data():
    # Before 2019 there are no growth predictions, so p_ey_adj is all NaN; a
    # blend resting on it scores NaN and must lose, not win by comparison quirk.
    rng = np.random.default_rng(0)
    n = 4000
    y = rng.normal(size=n)
    df = pd.DataFrame({"date": np.repeat(pd.to_datetime(["2015-06-30", "2015-12-31"]), n // 2),
                       "sic2": "35", "y": y, "p_fv": rng.random(n), "p_ps": rng.random(n),
                       "p_fcf": pd.Series(y).rank(pct=True).values, "p_ey_adj": np.nan})
    best = FVB.best_weights(df, step=0.5)
    assert best["p_ey_adj"] == 0.0 and best["p_fcf"] > 0
