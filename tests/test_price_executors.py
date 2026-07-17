"""Price-derived executors: SQL shape + real computation in ClickHouse (chdb)."""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "metrics", "engine"))
from price_executors import PRICE_EXECUTORS, render  # noqa: E402


def test_every_executor_reads_prices_and_names_its_metric():
    for mid, fn in PRICE_EXECUTORS.items():
        sql = fn()
        assert "FROM prices" in sql
        assert f"AS {mid}" in sql


def test_windows_use_trailing_frames():
    assert "ROWS BETWEEN 49 PRECEDING AND CURRENT ROW" in render("sma_50")
    assert "sqrt(252)" in render("volatility_1y")
    assert "lagInFrame(close, 21)" in render("return_1m")


# --- real execution on a deterministic series -------------------------------

# close = 100 + t for t in 0..299 (monotonically rising); high=low=close.
_SERIES = (
    "SELECT 'AAA' AS symbol, toDate('2024-01-01') + number AS dt, "
    "(100 + number)::Float64 AS close, (100 + number)::Float64 AS adj_close, "
    "(100 + number)::Float64 AS high, (100 + number)::Float64 AS low, "
    "1000.0 AS volume FROM numbers(300)"
)


def _last(chdb, mid: str) -> float:
    sql = (f"SELECT {mid} FROM (WITH prices AS ({_SERIES}) {render(mid)}) "
           f"WHERE {mid} IS NOT NULL ORDER BY dt DESC LIMIT 1 FORMAT CSV")
    return float(chdb.query(sql).bytes().decode().strip())


def test_executors_compute_correct_values_in_clickhouse():
    chdb = pytest.importorskip("chdb")

    # close 399 vs 398 one bar back
    assert round(_last(chdb, "return_1d"), 3) == 0.251
    # avg(close[250..299]) = avg(350..399) = 374.5
    assert _last(chdb, "sma_50") == 374.5
    # rising series: latest high is the 52w high -> 0% off
    assert _last(chdb, "pct_off_52w_high") == 0.0
    # monotonic rise -> no down days -> RSI maxes at 100
    assert _last(chdb, "rsi_14") == 100.0
    # sma_200 = avg(close[100..299]) = avg(200..399) = 299.5
    assert _last(chdb, "sma_200") == 299.5
    # volatility is positive and finite on a moving series
    assert _last(chdb, "volatility_30d") > 0
