import math
from datetime import date, timedelta

import pytest

from src.transform import risk_profile as rp

START = date(2026, 1, 1)


def _dates(n):
    return [START + timedelta(days=i) for i in range(n)]


def _series(values):
    return list(zip(_dates(len(values)), values))


closes = _series([100.0 + i for i in range(130)])
bench = _series([100.0 * (1 + 0.01 * math.sin(i)) for i in range(130)])
stock = _series([100.0 * (v / 100.0) ** 2 for _, v in bench])
# 100 -> 120 -> 90 -> 95, padded flat so 6m coverage is met
series = _series([100.0] * 124 + [120.0, 90.0, 95.0])
d1, d2, d3 = date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)


def test_returns_over_each_window():
    p = rp.profile(closes, bench)
    assert p["return_1m"] == pytest.approx(closes[-1][1] / closes[-22][1] - 1)
    assert p["return_3m"] == pytest.approx(closes[-1][1] / closes[-64][1] - 1)
    assert p["return_6m"] == pytest.approx(closes[-1][1] / closes[-127][1] - 1)
    assert p["bars"] == 130 and p["as_of"] == closes[-1][0]


def test_short_history_returns_null():
    p = rp.profile(closes[:70], bench[:70])
    assert p["return_3m"] is not None and p["return_6m"] is None and p["beta_6m"] is None
    assert p["volatility_6m"] is None and p["max_drawdown_6m"] is None


def test_beta_of_twice_the_benchmark_is_two():
    assert rp.profile(stock, bench)["beta_6m"] == pytest.approx(2.0, rel=1e-6)


def test_corr_only_with_against():
    assert "corr_6m" not in rp.profile(stock, bench)
    assert rp.profile(stock, bench, against=bench)["corr_6m"] == pytest.approx(1.0)


def test_split_adjust_divides_closes_before_the_split():
    out = rp.split_adjust([(d1, 200.0), (d3, 100.0)], [(d2, 2.0)])
    assert out == [(d1, 100.0), (d3, 100.0)]


def test_max_drawdown():
    assert rp.profile(series, series)["max_drawdown_6m"] == pytest.approx(-0.25)


def test_volatility_annualizes_daily_log_returns():
    p = rp.profile(stock, bench)
    rets = [math.log(b[1] / a[1]) for a, b in zip(stock[-127:], stock[-126:])]
    mean = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1))
    assert p["volatility_6m"] == pytest.approx(sd * math.sqrt(252))
