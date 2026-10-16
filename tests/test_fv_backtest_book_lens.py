"""The backtest builds the book lens's panel point in time from its own series."""
import importlib.util
from datetime import date, timedelta
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("fvb_lens", Path("scripts/fv_backtest.py"))
fvb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fvb)

D = date(2026, 9, 30)
QS = [date(2025, 6, 30), date(2025, 9, 30), date(2025, 12, 31), date(2026, 3, 31), date(2026, 6, 30)]


def _series(sym, ni_q, eq=12e9, pref=1e9, gw=1e9, claims=None, prem=None):
    s = {}
    for f, v in (("stockholders_equity", eq), ("preferred_stock", pref), ("goodwill", gw)):
        s[(sym, "quarterly", f)] = [(q, v, q + timedelta(days=40)) for q in QS]
    s[(sym, "quarterly", "net_income")] = [(q, ni_q, q + timedelta(days=40)) for q in QS[1:]]
    if claims:
        s[(sym, "quarterly", "claims_incurred_net")] = [(q, claims, q + timedelta(days=40)) for q in QS[1:]]
        s[(sym, "quarterly", "premiums_earned_net")] = [(q, prem, q + timedelta(days=40)) for q in QS[1:]]
    return s


def test_a_bank_with_preferred_stock_gets_tangible_book_net_of_it():
    series = _series("BK", 0.1e9)
    rows = {"BK": {"price": 20.0, "mcap": 20.0 * 1e9}}
    p = fvb.lens_rows(series, {"BK": "6022"}, D, rows).row(0, named=True)
    assert p["cohort"] == "bank"
    assert p["tbvps"] == pytest.approx(10.0)
    assert p["rote"] == pytest.approx(0.4e9 / 10e9)


def test_a_pc_insurer_carries_its_loss_ratio():
    series = _series("PC", 0.1e9, claims=0.65e9, prem=1e9)
    rows = {"PC": {"price": 20.0, "mcap": 20.0 * 1e9}}
    p = fvb.lens_rows(series, {"PC": "6331"}, D, rows).row(0, named=True)
    assert p["cohort"] == "pc" and p["loss_ratio"] == pytest.approx(0.65)


def test_a_non_financial_is_left_out():
    rows = {"X": {"price": 20.0, "mcap": 20e9}}
    assert fvb.lens_rows(_series("X", 0.1e9), {"X": "3674"}, D, rows).height == 0


def test_an_ads_listing_is_left_out_of_the_backtest_panel():
    # The harness's share count is ordinary shares; an ADS price over it puts
    # tangible book per share hundreds of times too low (Banco de Chile 200:1).
    series = _series("BCH", 0.1e9)
    rows = {"BCH": {"price": 20.0, "mcap": 20.0 * 1e9}}
    assert fvb.lens_rows(series, {"BCH": "6022"}, D, rows, skip={"BCH"}).height == 0
