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
        rows.append(pd.DataFrame({"key": [f"{d}|{i}" for i in range(n)], "date": pd.Timestamp("2025-01-31") + pd.offsets.MonthEnd(d),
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


def test_the_gate_refuses_a_baseline_without_the_same_gaps():
    import pytest
    cand = _frame(4)
    base = cand.copy()
    base["guide_gap"] = np.nan
    with pytest.raises(ValueError, match="FV_FORECAST_GUIDANCE=divergent"):
        FVB.gate_report(base, cand, 50)
    with pytest.raises(ValueError, match="FV_X_GUIDE_MODE=0"):
        FVB.gate_report(base.drop(columns="guide_gap"), cand, 50)


def test_the_gate_refuses_an_empty_divergent_set():
    import pytest
    f = _frame(5)
    with pytest.raises(ValueError, match="no divergent rows"):
        FVB.gate_report(f, f.copy(), 500)


def _improved(seed):
    base = _frame(seed, div_signal=0.0)
    cand = base.copy()
    m = cand.guide_gap > 50
    cand.loc[m, "upside"] = cand.loc[m, "y"] + 0.01 * np.arange(m.sum())
    return base, cand, m


def test_blend_does_not_ship_when_the_overall_ic_falls():
    base, cand, m = _improved(1)
    rng = np.random.default_rng(99)
    cand.loc[~m, "upside"] = rng.normal(size=int((~m).sum()))  # scrambled elsewhere
    rep = FVB.gate_report(base, cand, 50)
    assert rep["div_ic_cand"] > rep["div_ic_base"]
    assert rep["ic_cand"] < rep["ic_base"]
    assert rep["ships"] != "blend"


def test_blend_does_not_ship_when_a_spread_flips_sign():
    base, cand, m = _improved(1)
    cand["verdict"] = cand.verdict.map({"undervalued": "expensive", "expensive": "undervalued",
                                        "fair": "fair"})
    rep = FVB.gate_report(base, cand, 50)
    assert rep["div_ic_cand"] > rep["div_ic_base"]
    assert rep["ic_cand"] >= rep["ic_base"]
    sb, sc = rep["spreads_base"], rep["spreads_cand"]
    assert any(np.sign(sb[k]) != np.sign(sc[k]) for k in sb)
    assert rep["ships"] != "blend"


# ---------------------------------------------------------------- the year-ago base

from datetime import date  # noqa: E402


def _aehr_guide(filed=date(2026, 7, 15)):
    return {"metric": "revenue", "scope": "year", "fiscal_year": 2027, "fiscal_quarter": 0,
            "period_end": date(2027, 6, 30), "unit": "usd", "low": 130e6, "high": 150e6,
            "prior_low": None, "prior_high": None, "filed": filed}


def test_a_stated_year_end_finds_the_prior_fiscal_year_a_month_off():
    # AEHR: the guide's stated end (June 25) rolls to 2027-06-30; the filed year closed 2026-05-29.
    series = {("AEHR", "annual", "revenue"): [(date(2026, 5, 29), 50.0e6, date(2026, 7, 10))]}
    assert FVB._year_ago(series, "AEHR", "year", date(2027, 6, 30), date(2026, 7, 15)) == 50.0e6
    g = FVB.guidance_at(series, {"AEHR": [_aehr_guide()]}, "AEHR", date(2026, 7, 31))
    assert g["year_ago"] == 50.0e6
    assert abs(g["implied_growth"] - 180.0) < 1e-9


def test_the_latest_prior_year_wins_over_an_older_one_also_in_range():
    # 2026-05-29 is 397 days before the guided end; 2026-04-30 (426 days, e.g. a
    # fiscal-year change) is also in range but older.
    pts = [(date(2026, 4, 30), 60.0e6, date(2026, 6, 10)),
           (date(2026, 5, 29), 50.0e6, date(2026, 7, 10))]
    series = {("AEHR", "annual", "revenue"): pts}
    assert FVB._year_ago(series, "AEHR", "year", date(2027, 6, 30), date(2026, 7, 15)) == 50.0e6
    # Two years back (2025-05-30, 761 days) is not a year-ago base.
    series = {("AEHR", "annual", "revenue"): [(date(2025, 5, 30), 60.0e6, date(2025, 7, 10))]}
    assert FVB._year_ago(series, "AEHR", "year", date(2027, 6, 30), date(2026, 7, 15)) is None


def test_a_year_not_yet_filed_is_not_the_base():
    pts = [(date(2026, 4, 30), 60.0e6, date(2026, 6, 10)),
           (date(2026, 5, 29), 50.0e6, date(2026, 7, 20))]
    series = {("AEHR", "annual", "revenue"): pts}
    assert FVB._year_ago(series, "AEHR", "year", date(2027, 6, 30), date(2026, 7, 15)) == 60.0e6
