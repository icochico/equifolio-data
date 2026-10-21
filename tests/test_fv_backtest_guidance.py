import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd

spec = importlib.util.spec_from_file_location("fvb", Path("scripts/fv_backtest.py"))
FVB = importlib.util.module_from_spec(spec)
spec.loader.exec_module(FVB)


def test_the_gap_is_points_between_a_year_guide_and_the_forecast():
    inp = {"forward_revenue_growth": -0.035,
           "guidance": {"scope": "year", "implied_growth": 180.0}}
    assert FVB.guide_gap(inp) == 183.5


def test_a_quarter_guide_or_no_forecast_has_no_gap():
    assert FVB.guide_gap({"forward_revenue_growth": 0.1,
                          "guidance": {"scope": "quarter", "implied_growth": 90.0}}) is None
    assert FVB.guide_gap({"forward_revenue_growth": None,
                          "guidance": {"scope": "year", "implied_growth": 90.0}}) is None
    assert FVB.guide_gap({"forward_revenue_growth": 0.1}) is None


def _frame(seed, n_dates=6, n=60, div_signal=0.0, base_signal=0.3):
    rng = np.random.default_rng(seed)
    rows = []
    for d in range(n_dates):
        y = rng.normal(size=n)
        gap = np.where(np.arange(n) < 10, 100.0, np.nan)
        signal = np.where(np.isnan(gap), base_signal, div_signal)
        up = signal * y + rng.normal(size=n)
        verdict = np.where(up > 0.5, "undervalued", np.where(up < -0.5, "expensive", "fair"))
        rows.append(pd.DataFrame({"date": pd.Timestamp("2025-01-31") + pd.offsets.MonthEnd(d),
                                  "upside": up, "y": y, "guide_gap": gap, "verdict": verdict,
                                  "price": 10.0, "fair_value": 10.0 * (1 + up.clip(-0.9, None)),
                                  "ret": y.clip(-0.9, None)}))
    return pd.concat(rows, ignore_index=True)


def test_blend_ships_when_divergent_rows_improve_and_nothing_else_falls():
    base = _frame(1, div_signal=0.0)
    cand = base.copy()
    m = cand.guide_gap > 50
    cand.loc[m, "upside"] = cand.loc[m, "y"] + 0.01 * np.arange(m.sum())  # divergent rows now rank right
    rep = FVB.gate_report(base, cand, 50)
    assert rep["ships"] == "blend"


def test_withhold_ships_when_blend_fails_but_divergent_rows_are_the_worst_errors():
    base = _frame(2, div_signal=0.0)
    m = base.guide_gap > 50
    base.loc[m, "fair_value"] = base.loc[m, "price"] * 0.1   # wildly wrong on the divergent rows
    rep = FVB.gate_report(base, base.copy(), 50)
    assert rep["ships"] == "withhold"


def test_nothing_ships_when_neither_test_passes():
    base = _frame(3, div_signal=0.0)
    m = base.guide_gap > 50
    base.loc[m, "fair_value"] = base.loc[m, "price"] * (1 + base.loc[m, "ret"])  # perfect there
    rep = FVB.gate_report(base, base.copy(), 50)
    assert rep["ships"] == "none"
