import importlib.util
from datetime import date
from pathlib import Path

import numpy as np
import pytest

spec = importlib.util.spec_from_file_location("ratings_fit", Path("scripts/ratings_fit.py"))
RF = importlib.util.module_from_spec(spec)
spec.loader.exec_module(RF)


def test_ridge_recovers_coefficients():
    rng = np.random.default_rng(0)
    X = rng.normal(size=(2000, 3))
    y = 0.5 + X @ np.array([1.0, -2.0, 0.0]) + rng.normal(scale=0.01, size=2000)
    b0, b = RF.ridge(X, y, lam=1e-6)
    assert b0 == pytest.approx(0.5, abs=0.01)
    assert b == pytest.approx([1.0, -2.0, 0.0], abs=0.01)


def test_logistic_recovers_direction_and_rare_base_rate():
    rng = np.random.default_rng(1)
    X = rng.normal(size=(20000, 2))
    p = 1 / (1 + np.exp(-(-3.0 + 1.5 * X[:, 0])))
    y = (rng.random(20000) < p).astype(float)
    b0, b = RF.logistic(X, y, lam=1e-4)
    assert b0 == pytest.approx(-3.0, abs=0.2)
    assert b[0] == pytest.approx(1.5, abs=0.2) and abs(b[1]) < 0.15


def test_walk_forward_never_trains_on_an_unfinished_window():
    dates = [date(y, m, 28) for y in range(2017, 2026) for m in (3, 6, 9, 12)]
    folds = RF.walk_forward_years(dates, horizon_days=730, first_test_year=2021)
    for year, train, test in folds:
        assert all(d.year == year for d in test)
        assert all((date(year, 1, 1) - d).days >= 730 for d in train)


def test_auc():
    assert RF.auc(np.array([0.1, 0.2, 0.8, 0.9]), np.array([0, 0, 1, 1])) == 1.0
    assert RF.auc(np.array([0.9, 0.8, 0.2, 0.1]), np.array([0, 0, 1, 1])) == 0.0


def test_health_evaluation_ignores_unlabelled_rows():
    import polars as pl
    rng = np.random.default_rng(2)
    n = 2000
    y = (rng.random(n) < 0.1).astype(float)
    o = pl.DataFrame({"date": [date(2021, 6, 30)] * n, "symbol": [f"S{i}" for i in range(n)],
                      "y": list(y[:-100]) + [None] * 100, "y_ret3": [0.0] * n,
                      "base_financial_health_score": rng.random(n), "base_altman_z_score": rng.random(n),
                      "pred": list(0.05 + 0.5 * y[:-100]) + [0.1] * 100, "score": [50.0] * n, "year": [2021] * n})
    rep = RF._evaluate("health", o)
    assert 0.05 < rep["base_rate"] < 0.15
    assert rep["oos_rows"] == n - 100


def test_logistic_survives_separable_data():
    X = np.vstack([np.full((50, 2), -5.0), np.full((50, 2), 5.0)])
    y = np.array([0.0] * 50 + [1.0] * 50)
    b0, b = RF.logistic(X, y, lam=1e-3)
    assert np.isfinite(b0) and np.all(np.isfinite(b)) and b[0] > 0


def test_logistic_does_not_diverge_on_heavy_tailed_inputs():
    # Undamped Newton blew up on a fold of the real panel (|w| 3 -> 1e20).
    rng = np.random.default_rng(28)
    X = rng.standard_t(1.5, size=(3700, 11))
    z = -2.5 + 0.8 * np.clip(X[:, 0], -5, 5)
    y = (rng.random(3700) < 1 / (1 + np.exp(-z))).astype(float)
    b0, b = RF.logistic(X, y, lam=1e-3)
    assert np.isfinite(b0) and np.all(np.abs(b) < 10) and b[0] > 0


def test_lambda_search_is_skipped_without_rows_to_fit_on():
    X, y = np.zeros((0, 3)), np.zeros(0)
    Xv, yv = np.random.default_rng(0).normal(size=(50, 3)), np.array([0.0, 1.0] * 25)
    assert RF._fit_one("health", {}, X, y, Xv, yv)[2] == RF.DEFAULT_LAMBDA


def test_sign_constrained_fit_drops_an_input_that_fits_the_wrong_way():
    rng = np.random.default_rng(4)
    X = rng.normal(size=(5000, 3))
    X[:, 2] = -0.9 * X[:, 0] + 0.1 * rng.normal(size=5000)   # collinear, so it can take a perverse sign
    p = 1 / (1 + np.exp(-(-2.0 + 1.0 * X[:, 0] + 0.5 * X[:, 1] + 0.3 * X[:, 2])))
    y = (rng.random(5000) < p).astype(float)
    signs = [1, 1, 1]                                           # input 2 must raise the risk; it fits at -0.5
    b0, b = RF.fit_signed(RF.logistic, X, y, 1e-3, signs)
    assert all(c * s >= 0 for c, s in zip(b, signs))
    assert b[2] == 0.0 and b[0] > 0


def test_sign_constrained_fit_leaves_a_consistent_model_alone():
    rng = np.random.default_rng(5)
    X = rng.normal(size=(5000, 2))
    y = 0.5 + X @ np.array([1.0, -2.0]) + rng.normal(scale=0.01, size=5000)
    b0, b = RF.fit_signed(RF.ridge, X, y, 1e-6, [1, -1])
    assert b == pytest.approx([1.0, -2.0], abs=0.01)


def test_growth_lambda_is_chosen_for_calibration_not_rank():
    # Growth is read through absolute anchors, so a prediction shrunk 10x is
    # worse even when it ranks companies identically.
    yv = np.array([0.0, 0.1, 0.2, 0.4])
    assert RF._val_metric("growth", yv, yv) > RF._val_metric("growth", yv / 10, yv)
    # Quality is a rank: scale does not matter.
    assert RF._val_metric("quality", yv / 10, yv) == pytest.approx(RF._val_metric("quality", yv, yv))


def test_fit_model_gives_each_size_tier_its_own_slope():
    import polars as pl
    rng = np.random.default_rng(6)
    n = 4000
    x = rng.normal(size=n)
    mcap = np.where(np.arange(n) % 2 == 0, 5e8, 5e10)
    y = np.where(mcap < 1e9, 0.1 * x, 0.6 * x) + rng.normal(scale=0.01, size=n)
    dates = [date(2018, 6, 30) if i < n // 2 else date(2019, 6, 30) for i in range(n)]
    prep = pl.DataFrame({"date": dates, "symbol": [f"S{i}" for i in range(n)], "a": x, "_tier_by": mcap, "y": y})
    rating = {"link": "identity", "inputs": [{"key": "a"}],
              "tiers": [{"name": "small", "max_mcap": 1e9}, {"name": "large", "max_mcap": None}]}
    fit_part, val_part = prep.filter(pl.col("date").dt.year() == 2018), prep.filter(pl.col("date").dt.year() == 2019)
    installed, _ = RF._fit_model("growth", rating, fit_part, val_part, prep, {"a": 0.0}, {"a": 1.0})
    small, large = installed["tiers"]
    assert small["coef"]["a"] == pytest.approx(0.1, abs=0.02)
    assert large["coef"]["a"] == pytest.approx(0.6, abs=0.05)


def test_fit_model_without_tiers_installs_flat_coefficients():
    import polars as pl
    rng = np.random.default_rng(7)
    x = rng.normal(size=1000)
    prep = pl.DataFrame({"date": [date(2018, 6, 30)] * 500 + [date(2019, 6, 30)] * 500,
                         "symbol": [f"S{i}" for i in range(1000)], "a": x, "_tier_by": [1e9] * 1000,
                         "y": 0.3 * x + rng.normal(scale=0.01, size=1000)})
    rating = {"link": "identity", "inputs": [{"key": "a"}]}
    installed, _ = RF._fit_model("growth", rating, prep.head(500), prep.tail(500), prep, {"a": 0.0}, {"a": 1.0})
    assert "tiers" not in installed and installed["inputs"][0]["coef"] == pytest.approx(0.3, abs=0.02)


def test_the_quality_return_check_is_judged_on_medians():
    # A few 10x rallies (2023's AI and space names) decide a mean; the median
    # company in each band does not move with them.
    import polars as pl
    n = 400
    score = [90.0] * n + [10.0] * n
    ret = [0.0] * n + [-0.4] * (n - 10) + [20.0] * 10
    o = pl.DataFrame({"date": [date(2022, 6, 30)] * (2 * n), "symbol": [f"S{i}" for i in range(2 * n)],
                      "y": [0.7] * n + [0.3] * n, "y_ret3": ret, "base_profitability_score": [50.0] * (2 * n),
                      "pred": [0.7] * n + [0.3] * n, "score": score, "year": [2022] * (2 * n)})
    rep = RF._evaluate("quality", o)
    assert rep["ret3_median_spread_top_bottom"] == pytest.approx(0.4)
    assert rep["ret3_spread_top_bottom"] < 0          # the mean says the opposite


def test_health_thresholds_follow_the_base_rate():
    # Set for a 12.2% distress rate; the resellable label gives 5.8%, which put
    # 55% of companies in Excellent. Bands keep their risk relative to the average.
    rel = [[0.0822, 100], [0.2467, 80], [0.5757, 60], [1.2336, 40], [2.4671, 20], [4.9342, 0]]
    got = RF.scale_anchors(rel, 0.058)
    assert got[1] == [pytest.approx(0.2467 * 0.058, rel=1e-4), 80]
    assert [a[1] for a in got] == [100, 80, 60, 40, 20, 0]


def test_momentum_is_fitted_on_six_month_returns_against_ret_6m():
    assert RF.TARGET["momentum"] == ("y_ret6", 184, 2019)
    assert RF.BASELINES["momentum"] == [("ret_6m", 1)]


def test_momentum_fails_the_gate_when_its_top_band_trails_its_bottom():
    # A model can out-rank the baseline on IC and still have its Excellent band
    # do worse than its Very Poor one: the card would then say the opposite of what happened.
    import polars as pl
    rows = []
    for d in (date(2022, 3, 31), date(2022, 6, 30), date(2022, 9, 30)):
        for i in range(60):
            top = i < 30
            rows.append({"date": d, "symbol": f"S{i}", "y": (0.1 if top else -0.1) + i * 1e-4,
                         "y_ret3": 0.0, "base_ret_6m": float(-i), "pred": float(60 - i),
                         "score": 90.0 if i == 0 else (10.0 if i == 59 else 50.0), "year": 2022})
    o = pl.DataFrame(rows)
    rep = RF._evaluate("momentum", o)
    assert rep["ic"]["ic"] > 0
    o2 = o.with_columns(pl.when(pl.col("symbol") == "S0").then(-1.0).when(pl.col("symbol") == "S59")
                        .then(1.0).otherwise(pl.col("y")).alias("y"))
    assert RF._evaluate("momentum", o2)["gate"] == "FAIL"
