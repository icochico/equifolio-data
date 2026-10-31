from datetime import date, timedelta

import polars as pl
import pytest

from src.transform.ratings import features as F
from src.transform.ratings import targets as T
from tests.test_ratings_features import monthly, quarters, store

Q = [date(2024, 3, 31) + timedelta(days=91 * i) for i in range(12)]


def test_growth_target_is_next_year_over_this_year():
    rows = quarters("X", "revenue", zip(Q, [100] * 4 + [100] * 4 + [150] * 4))
    t = T.growth_target(store(rows), Q[7] + timedelta(days=1), lag=0).row(0, named=True)
    assert t["y_growth"] == pytest.approx(0.5)


def _filing(sym, until):
    """Quarterly revenue filed 40 days after each quarter end, Q1 2023 to `until`."""
    ends, d = [], date(2023, 3, 31)
    while d <= until:
        ends.append(d)
        d = (d + timedelta(days=95)).replace(day=1) - timedelta(days=1)
        d = date(d.year, d.month, 28) if d.month == 2 else d
    return quarters(sym, "revenue", [(e, 100.0) for e in ends])


AS_OF = date(2024, 1, 31)


def test_distress_on_an_80pct_collapse():
    px = monthly("X", AS_OF, 30, lambda i: 10.0 if i < 10 else 1.5)
    t = T.distress_target(store(_filing("X", date(2026, 6, 30)), px), AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 1


def test_an_acquisition_at_a_premium_is_not_distress():
    # Filings and prices stop at 12, above the 10 on the date: taken over.
    px = monthly("X", AS_OF, 9, lambda i: 10.0 if i < 6 else 12.0)
    t = T.distress_target(store(_filing("X", date(2024, 6, 30)), px), AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def test_stopping_filing_after_a_halving_is_distress():
    px = monthly("X", AS_OF, 9, lambda i: 10.0 if i < 6 else 4.0)
    t = T.distress_target(store(_filing("X", date(2024, 6, 30)), px), AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 1


def test_a_company_that_stops_filing_with_no_price_is_not_called_distressed():
    t = T.distress_target(store(_filing("X", date(2024, 6, 30)), monthly("X", AS_OF, 1, lambda i: 10.0)),
                          AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def _burner(sym):
    return (quarters(sym, "operating_cash_flow", zip([date(2023, 3, 31), date(2023, 6, 30), date(2023, 9, 30),
                                                      date(2023, 12, 31)], [-10] * 4))
            + [(sym, "mv", "quarterly", date(2024, 9, 30), "share_count_growth", 40.0, date(2024, 9, 30))])


def test_rescue_dilution_while_burning_cash_is_distress():
    rows = _burner("X") + _filing("X", date(2026, 6, 30))
    px = monthly("X", date(2023, 12, 31), 32, lambda i: 10.0 if i < 12 else 4.0)
    t = T.distress_target(store(rows, px), date(2024, 2, 29), data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 1


def test_a_growth_company_raising_equity_is_not_distress():
    rows = _burner("X") + _filing("X", date(2026, 6, 30))
    px = monthly("X", date(2023, 12, 31), 32, lambda i: 10.0 + 0.2 * i)
    t = T.distress_target(store(rows, px), date(2024, 2, 29), data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def test_a_halving_that_still_trades_and_files_is_not_distress():
    px = monthly("X", AS_OF, 32, lambda i: 10.0 if i < 12 else 4.0)
    t = T.distress_target(store(_filing("X", date(2026, 6, 30)), px), AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def test_censored_windows_are_dropped():
    px = monthly("X", date(2025, 1, 31), 14, lambda i: 10.0)
    assert T.distress_target(store([], px), date(2025, 1, 31), data_end=date(2026, 3, 1)).is_empty()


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
    px = monthly("X", AS_OF, 30, lambda i: 10.0 if i < 6 else 1.5 if i < 14 else 6.0)
    t = T.distress_target(store(_filing("X", date(2026, 6, 30)), px), AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def test_a_rescue_raise_that_restores_the_price_is_not_distress():
    rows = _burner("X") + _filing("X", date(2026, 6, 30))
    px = monthly("X", date(2023, 12, 31), 32, lambda i: 10.0 if i < 12 else 4.0 if i < 20 else 9.0)
    t = T.distress_target(store(rows, px), date(2024, 2, 29), data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def test_a_split_is_not_a_collapse():
    # 10:1 in month 8, recorded in corporate actions: the index does not fall.
    px = monthly("X", AS_OF, 30, lambda i: 100.0 if i < 8 else 10.0)
    t = T.distress_target(store(_filing("X", date(2026, 6, 30)), px, actions=[("X", date(2024, 9, 15), 10.0)]),
                          AS_OF, data_end=date(2026, 9, 1))
    assert t["y_distress"][0] == 0


def test_three_year_return_against_the_universe_mean():
    px = (monthly("X", AS_OF, 40, lambda i: 10.0 * 1.01 ** i) + monthly("Y", AS_OF, 40, lambda i: 10.0))
    t = dict(T.excess_return(store([], px), AS_OF, 3, ["X", "Y"]).iter_rows())
    assert t["X"] > 0 > t["Y"]


def test_an_insurers_growth_target_is_its_premium_growth():
    rows = (quarters("X", "revenue", zip(Q, [100] * 4 + [100] * 4 + [300] * 4))
            + quarters("X", "premiums_written_gross", zip(Q, [100] * 8 + [120] * 4)))
    t = T.growth_target(store(rows, sic={"X": "6331"}), Q[7] + timedelta(days=1), lag=0).row(0, named=True)
    assert t["y_growth"] == pytest.approx(0.2)


def test_the_insurer_quality_target_ranks_future_roe_among_insurers():
    ends = [date(2025, 12, 31), date(2026, 12, 31)]
    rows = []
    for sym, ni in (("A", 5.0), ("B", 15.0), ("C", 30.0)):
        for e in ends:
            rows += [(sym, "fs", "annual", e, "net_income", ni, e + timedelta(days=60)),
                     (sym, "fs", "annual", e, "stockholders_equity", 100.0, e + timedelta(days=60))]
    t = T.quality_target_insurer(store(rows, sic={"A": "6331", "B": "6331", "C": "6331"}), date(2025, 6, 30),
                                 ["A", "B", "C"])
    got = dict(zip(t["symbol"], t["y_quality_ins"]))
    assert got["A"] < got["B"] < got["C"]


def test_forward_excess_is_against_the_median_company_over_n_months():
    import math
    start = date(2025, 1, 31)
    px = (monthly("A", start, 8, lambda i: 10.0 * (1.2 if i >= 6 else 1.0))
          + monthly("B", start, 8, lambda i: 10.0)
          + monthly("C", start, 8, lambda i: 10.0 * (1.1 if i >= 6 else 1.0)))
    t = {r["symbol"]: r["y_ret6"] for r in T.forward_excess(store([], px), start, 6, ["A", "B", "C"])
         .iter_rows(named=True)}
    assert t["A"] == pytest.approx(math.log(1.2) - math.log(1.1), rel=1e-6)
    assert t["C"] == pytest.approx(0.0, abs=1e-9)


def test_forward_excess_is_empty_before_the_window_closes():
    px = monthly("A", date(2025, 1, 31), 3, lambda i: 10.0)
    assert T.forward_excess(store([], px), date(2025, 1, 31), 6, ["A"]).is_empty()
