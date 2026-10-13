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
