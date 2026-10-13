from datetime import date, timedelta

import polars as pl
import pytest

from src.transform.ratings import features as F
from src.transform.ratings import targets as T
from tests.test_ratings_features import quarters, store, weekly

Q = [date(2024, 3, 31) + timedelta(days=91 * i) for i in range(12)]


def test_growth_target_is_next_year_over_this_year():
    rows = quarters("X", "revenue", zip(Q, [100] * 4 + [100] * 4 + [150] * 4))
    t = T.growth_target(store(rows), Q[7] + timedelta(days=1), lag=0).row(0, named=True)
    assert t["y_growth"] == pytest.approx(0.5)


def test_distress_on_an_80pct_collapse():
    px = weekly("X", date(2024, 1, 1), 130, lambda i: 10.0 if i < 60 else 1.5)
    t = T.distress_target(store([], px), date(2024, 1, 8), data_end=date(2026, 6, 1))
    assert t["y_distress"][0] == 1


def test_an_acquisition_at_a_premium_is_not_distress():
    # Trading stops at 12 (above the 10 on the date): taken over, not failed.
    px = weekly("X", date(2024, 1, 1), 40, lambda i: 10.0 if i < 30 else 12.0)
    t = T.distress_target(store([], px), date(2024, 1, 8), data_end=date(2026, 6, 1))
    assert t["y_distress"][0] == 0


def test_stopping_after_a_halving_is_distress():
    px = weekly("X", date(2024, 1, 1), 40, lambda i: 10.0 if i < 30 else 4.0)
    t = T.distress_target(store([], px), date(2024, 1, 8), data_end=date(2026, 6, 1))
    assert t["y_distress"][0] == 1


def test_rescue_dilution_while_burning_cash_is_distress():
    rows = (quarters("X", "operating_cash_flow", zip(Q[:4], [-10] * 4))
            + [("X", "mv", "quarterly", Q[3], "share_count_growth", 40.0, Q[3])]
            + [("X", "mv", "quarterly", Q[7], "share_count_growth", 40.0, Q[7])])
    # The raise comes at a depressed price: the stock halves (not an 80% collapse).
    px = weekly("X", date(2024, 1, 1), 180, lambda i: 10.0 if i < 80 else 4.0)
    t = T.distress_target(store(rows, px), Q[3] + timedelta(days=50), data_end=date(2027, 6, 1))
    assert t["y_distress"][0] == 1


def test_a_growth_company_raising_equity_is_not_distress():
    rows = (quarters("X", "operating_cash_flow", zip(Q[:4], [-10] * 4))
            + [("X", "mv", "quarterly", Q[7], "share_count_growth", 40.0, Q[7])])
    px = weekly("X", date(2024, 1, 1), 180, lambda i: 10.0 + 0.1 * i)
    t = T.distress_target(store(rows, px), Q[3] + timedelta(days=50), data_end=date(2027, 6, 1))
    assert t["y_distress"][0] == 0


def test_a_halving_that_still_trades_is_not_a_stop():
    # Down 60% two years on, but still listed at the end of the data.
    px = weekly("X", date(2024, 1, 1), 150, lambda i: 10.0 if i < 60 else 4.0)
    t = T.distress_target(store([], px), date(2024, 1, 8), data_end=date(2026, 11, 1))
    assert t["y_distress"][0] == 0


def test_censored_windows_are_dropped():
    px = weekly("X", date(2025, 1, 6), 60, lambda i: 10.0)
    assert T.distress_target(store([], px), date(2025, 1, 13), data_end=date(2026, 3, 1)).is_empty()


def test_quality_target_ranks_future_returns_on_capital():
    # ROIC from the filed annual statements (not findata's roic metric, NaN for most filers).
    ends = [date(2025, 12, 31), date(2026, 12, 31)]
    rows = []
    for sym, oi in (("A", 5.0), ("B", 15.0), ("C", 30.0)):
        for e in ends:
            rows += [(sym, "fs", "annual", e, "operating_income", oi, e + timedelta(days=60)),
                     (sym, "fs", "annual", e, "stockholders_equity", 100.0, e + timedelta(days=60))]
    t = T.quality_target(store(rows, sic={"A": "1", "B": "1", "C": "1"}), date(2025, 6, 30), ["A", "B", "C"])
    got = dict(zip(t["symbol"], t["y_quality"]))
    assert got["A"] < got["B"] < got["C"]


def test_quality_target_ignores_periods_outside_the_window():
    rows = [("A", "fs", "annual", date(2024, 12, 31), "operating_income", 50.0, date(2025, 2, 1)),
            ("A", "fs", "annual", date(2024, 12, 31), "stockholders_equity", 100.0, date(2025, 2, 1))]
    assert T.quality_target(store(rows, sic={"A": "1"}), date(2025, 6, 30), ["A"]).is_empty()


def test_a_crash_that_recovers_is_not_distress():
    # Down 85% at the trough, back to 60% of the start by the end of the window.
    px = weekly("X", date(2024, 1, 1), 130, lambda i: 10.0 if i < 30 else 1.5 if i < 80 else 6.0)
    t = T.distress_target(store([], px), date(2024, 1, 8), data_end=date(2026, 6, 1))
    assert t["y_distress"][0] == 0


def test_a_rescue_raise_that_restores_the_price_is_not_distress():
    rows = (quarters("X", "operating_cash_flow", zip(Q[:4], [-10] * 4))
            + [("X", "mv", "quarterly", Q[7], "share_count_growth", 40.0, Q[7])])
    px = weekly("X", date(2024, 1, 1), 180, lambda i: 10.0 if i < 80 else 4.0 if i < 120 else 9.0)
    t = T.distress_target(store(rows, px), Q[3] + timedelta(days=50), data_end=date(2027, 6, 1))
    assert t["y_distress"][0] == 0
