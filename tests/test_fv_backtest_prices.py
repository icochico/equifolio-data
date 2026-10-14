"""The fair-value backtest on resellable prices: the ratings' monthly closes
(IEX, else fails-to-deliver, else 13F), split-aware, for entry and outcome."""
from __future__ import annotations

import importlib.util
import math
from datetime import date
from pathlib import Path

import polars as pl
import pytest

_spec = importlib.util.spec_from_file_location(
    "fv_backtest", Path(__file__).resolve().parents[1] / "scripts" / "fv_backtest.py")
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)


def test_entry_price_is_the_resellable_month_end_close():
    m = pl.DataFrame({"symbol": ["A", "A"], "mo": [date(2026, 5, 31), date(2026, 6, 30)],
                      "px": [10.0, 11.0], "src": ["ftd", "iex"]})
    idx = bt.index_monthly(m)
    assert bt.entry_price(idx, "A", date(2026, 6, 30)) == (11.0, "iex")
    assert bt.entry_price(idx, "A", date(2026, 7, 10)) == (11.0, "iex")


def test_no_close_within_45_days_is_no_entry():
    m = pl.DataFrame({"symbol": ["A"], "mo": [date(2026, 3, 31)], "px": [10.0], "src": ["13f"]})
    assert bt.entry_price(bt.index_monthly(m), "A", date(2026, 6, 30)) is None


def test_forward_return_compounds_split_free_monthly_log_returns():
    mos = [date(2025, 6, 30)] + [date(2025 + (6 + i) // 12, (6 + i) % 12 + 1, 28) for i in range(12)]
    r = pl.DataFrame({"symbol": ["A"] * 13, "mo": mos, "ret": [None] + [0.01] * 12,
                      "split": [1.0] * 13})
    idx = bt.index_returns(r)
    assert bt.fwd_return(idx, "A", date(2025, 6, 30), 12) == pytest.approx(math.exp(0.12) - 1)


def test_a_split_between_the_share_count_and_the_price_rescales_the_shares():
    r = pl.DataFrame({"symbol": ["A"] * 3, "mo": [date(2026, 4, 30), date(2026, 5, 31), date(2026, 6, 30)],
                      "ret": [None, 0.0, 0.0], "split": [1.0, 4.0, 1.0]})
    idx = bt.index_returns(r)
    assert bt.splits_between(idx, "A", date(2026, 3, 31), date(2026, 6, 30)) == 4.0
    assert bt.splits_between(idx, "A", date(2026, 5, 31), date(2026, 6, 30)) == 1.0


def test_the_forward_switch_turns_the_arm_off():
    inp = {"forward_revenue_growth": 0.3, "peer_forward": [{"revenue_growth": 0.2}]}
    out = bt.with_forward(inp, "off", own=0.1, peers=[0.05])
    assert out["forward_revenue_growth"] is None and out["peer_forward"] == []


def test_the_forecast_replaces_trailing_growth_for_company_and_peers():
    inp = {"forward_revenue_growth": 0.3, "peer_forward": [{"revenue_growth": 0.2, "ev_sales": 3.0}]}
    out = bt.with_forward(inp, "forecast", own=0.1, peers=[0.05])
    assert out["forward_revenue_growth"] == 0.1 and out["peer_forward"][0]["revenue_growth"] == 0.05
    assert out["peer_forward"][0]["ev_sales"] == 3.0
