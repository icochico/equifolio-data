"""The backtest reads a new listing's prospectus figures as /v1/fundamentals does."""
from __future__ import annotations

import importlib.util
import os
from datetime import date

_spec = importlib.util.spec_from_file_location(
    "fv_backtest", os.path.join(os.path.dirname(__file__), "..", "scripts", "fv_backtest.py"))
bt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(bt)

IPO, TENQ = date(2026, 6, 12), date(2026, 8, 4)


def spacex():
    until = date(2027, 6, 12)
    return {
        ("SPCX", "annual", "operating_cash_flow"): [(date(2025, 12, 31), 6785.0, IPO, until)],
        ("SPCX", "quarterly", "operating_cash_flow"): [(date(2025, 3, 31), 727.0, IPO, until),
                                                       (date(2026, 3, 31), 1047.0, IPO, until)],
        ("SPCX", "ytd6", "operating_cash_flow"): [(date(2025, 6, 30), 351.0, TENQ, until),
                                                  (date(2026, 6, 30), 3466.0, TENQ, until)],
    }


def test_the_year_rolls_forward_on_the_10qs_year_to_date_once_it_is_filed():
    s = spacex()
    assert bt.ttm(s, "SPCX", "operating_cash_flow", date(2026, 9, 30)) == 6785 + 3466 - 351
    # Before the 10-Q: the prospectus year rolled forward by its first quarter.
    assert bt.ttm(s, "SPCX", "operating_cash_flow", date(2026, 7, 1)) == 6785 + 1047 - 727
    # Before the prospectus: nothing.
    assert bt.ttm(s, "SPCX", "operating_cash_flow", date(2026, 5, 1)) is None


def test_a_prospectus_figure_stops_counting_a_year_after_the_ipo():
    s = spacex()
    assert bt.ttm(s, "SPCX", "operating_cash_flow", date(2027, 6, 12)) is None


def test_rows_without_an_end_date_are_unaffected():
    rows = [(date(2025, 12, 31), 10.0, date(2026, 2, 1))]
    assert bt._known(rows, date(2026, 3, 1)) == [(date(2025, 12, 31), 10.0)]
