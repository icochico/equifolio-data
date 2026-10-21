"""Trailing-twelve-month fundamentals from filed statements."""
from __future__ import annotations

from datetime import date

from src.api.ttm import trailing, trailing_flow


def q(*pairs):
    return [(date.fromisoformat(d), v) for d, v in pairs]


def test_four_consecutive_quarters_are_summed():
    quarters = q(("2026-06-30", 4), ("2026-03-31", 3), ("2025-12-31", 2), ("2025-09-30", 1))
    r = trailing_flow(quarters, [], date(2026, 9, 25))
    assert r == {"value": 10, "period_end": date(2026, 6, 30), "basis": "quarters"}


def test_a_missing_fourth_quarter_rolls_the_fiscal_year_forward():
    """No Q4 row (a 10-K reports only the year): FY + H1 this year - H1 last year."""
    quarters = q(("2026-06-30", 30), ("2026-03-31", 25), ("2025-09-30", 22),
                 ("2025-06-30", 20), ("2025-03-31", 18))
    years = q(("2025-12-31", 85))
    r = trailing_flow(quarters, years, date(2026, 9, 25))
    assert r["basis"] == "rollforward"
    assert r["value"] == 85 + 30 + 25 - 20 - 18
    assert r["period_end"] == date(2026, 6, 30)


def test_a_stale_filer_gets_nothing_rather_than_an_old_year():
    assert trailing_flow([], q(("2024-12-31", 100)), date(2026, 9, 25)) is None


def test_growth_compares_like_with_like_a_year_apart():
    rows = [("revenue", "quarterly", date.fromisoformat(d), v, date(2026, 8, 1))
            for d, v in [("2026-06-30", 40), ("2026-03-31", 30), ("2025-12-31", 20), ("2025-09-30", 10),
                         ("2025-06-30", 8), ("2025-03-31", 6), ("2024-12-31", 4), ("2024-09-30", 2)]]
    t = trailing(rows, date(2026, 9, 25))
    assert t["flows"]["revenue"]["value"] == 100
    assert t["prior_flows"]["revenue"]["value"] == 20


def test_a_new_filers_year_to_date_rolls_the_prospectus_year_forward():
    """SpaceX: FY2025 from the prospectus, and the 10-Q's operating cash flow
    for the six months only, this year and last. No quarter is needed."""
    years = q(("2025-12-31", 6785))
    ytds = {6: q(("2026-06-30", 3466), ("2025-06-30", 351))}
    r = trailing_flow(q(("2026-03-31", 1047), ("2025-03-31", 727)), years, date(2026, 10, 20), ytds)
    assert r == {"value": 6785 + 3466 - 351, "period_end": date(2026, 6, 30), "basis": "rollforward"}


def test_quarters_still_win_when_they_reach_as_far():
    quarters = q(("2026-06-30", 30), ("2026-03-31", 25), ("2025-06-30", 20), ("2025-03-31", 18))
    ytds = {6: q(("2026-06-30", 54), ("2025-06-30", 37))}
    r = trailing_flow(quarters, q(("2025-12-31", 85)), date(2026, 9, 25), ytds)
    assert r["value"] == 85 + 30 + 25 - 20 - 18


def test_year_to_date_rows_reach_the_trailing_year():
    rows = [("operating_cash_flow", pt, date.fromisoformat(d), v, date(2026, 8, 4))
            for pt, d, v in [("annual", "2025-12-31", 6785), ("ytd6", "2026-06-30", 3466),
                             ("ytd6", "2025-06-30", 351), ("instant", "2026-06-30", 0)]]
    rows.append(("cash_and_equivalents", "instant", date(2025, 12, 31), 24747, date(2026, 6, 12)))
    t = trailing(rows, date(2026, 10, 20))
    assert t["flows"]["operating_cash_flow"]["value"] == 9900
    assert t["balance"]["cash_and_equivalents"]["value"] == 24747
