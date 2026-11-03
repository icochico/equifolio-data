"""The rate-linked DCF experiment (macro series spec §6.2): point-in-time rates and the gate."""
import importlib.util
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("fvb", Path("scripts/fv_backtest.py"))
BT = importlib.util.module_from_spec(spec)
spec.loader.exec_module(BT)


def frame(years: dict, ic_noise: float = 0.0) -> pd.DataFrame:
    """Rows whose dcf/price ratios are the given values, dated mid-year; `upside` tracks `y`
    so the date IC is high, less when noise is added."""
    rows = []
    rng = np.random.default_rng(0)
    for y, ratios in years.items():
        for q in (3, 6, 9, 12):
            for i in range(40):
                r = ratios[i % len(ratios)]
                yy = rng.normal()
                rows.append({"date": pd.Timestamp(y, q, 28), "price": 10.0, "dcf": 10.0 * r,
                             "y": yy, "upside": yy + rng.normal() * ic_noise})
    return pd.DataFrame(rows)


TR = {"undervalued": 0.03, "fair": 0.0, "expensive": -0.02}


def test_calibration_error_is_mean_abs_distance_of_yearly_medians():
    df = frame(years={2019: [0.9, 1.1, 1.0], 2020: [1.4, 1.4]})
    y = BT.yearly_calibration(df)
    assert y == {2019: pytest.approx(1.0), 2020: pytest.approx(1.4)}
    assert BT.calibration_error(y) == pytest.approx(0.2)


def test_rate_gate_needs_all_four():
    base = frame({2019: [1.0], 2020: [1.3], 2021: [0.75]}, ic_noise=0.5)
    better = frame({2019: [1.0], 2020: [1.1], 2021: [0.9]}, ic_noise=0.5)
    rep = BT.rate_gate_report(base, better, TR, TR)
    assert rep["fit_ok"] and rep["cal_ok"] and rep["ic_ok"] and rep["track_ok"] and rep["passes"]
    worse_ic = frame({2019: [1.0], 2020: [1.1], 2021: [0.9]}, ic_noise=3.0)
    assert not BT.rate_gate_report(base, worse_ic, TR, TR)["ic_ok"]
    assert not BT.rate_gate_report(base, better, TR, {**TR, "fair": TR["fair"] - 0.02})["passes"]
    flipped = {"undervalued": 0.0, "fair": 0.005, "expensive": -0.02}
    assert not BT.rate_gate_report(base, better, flipped, flipped)["track_ok"]
    off_fit = frame({2019: [1.2], 2020: [1.2], 2021: [1.2]}, ic_noise=0.5)
    assert not BT.rate_gate_report(base, off_fit, TR, TR)["fit_ok"]


def test_rates_at_uses_last_value_within_seven_days():
    rates = {"ust_par_10y": [(date(2026, 9, 30), 4.5)], "ust_real_10y": [(date(2026, 9, 30), 2.0)]}
    got = BT.rates_at(rates, date(2026, 10, 3))
    assert got["rf_10y"] == pytest.approx(0.045) and got["breakeven_10y"] == pytest.approx(0.025)
    assert BT.rates_at(rates, date(2026, 10, 9)) == {"rf_10y": None, "breakeven_10y": None}


def test_rates_at_never_reads_ahead():
    rates = {"ust_par_10y": [(date(2026, 9, 30), 4.5), (date(2026, 10, 2), 4.7)],
             "ust_real_10y": [(date(2026, 9, 30), 2.0)]}
    got = BT.rates_at(rates, date(2026, 10, 1))
    assert got["rf_10y"] == pytest.approx(0.045) and got["breakeven_10y"] == pytest.approx(0.025)


def test_calibration_counts_the_spec_years_only():
    df = frame(years={2017: [3.0], 2018: [1.0], 2025: [1.2], 2026: [5.0]})
    assert set(BT.yearly_calibration(df)) == {2018, 2025}
